/**
 * Streaming query via Server-Sent Events.
 *
 * Native EventSource only supports GET; our query endpoint is POST.
 * @microsoft/fetch-event-source handles POST + SSE correctly.
 *
 * SSE event format from backend (app/api/queries_api.py):
 *   data: {"type": "sources", "sources": [...]}
 *   data: {"type": "token",   "content": "..."}
 *   data: {"type": "done"}
 */
import { fetchEventSource } from '@microsoft/fetch-event-source'
import { getAccessToken } from '@/auth/getAccessToken'
import type { AgentRequest, ContinuationContext, QueryRequest, SourceChunk, SseEvent, UsageInfo } from '@/types/api'

/** Account ID accessor — mirrors the module-level value in client.ts. */
let _activeAccountId: string | null = null

export function setStreamingAccountId(accountId: string | null): void {
  _activeAccountId = accountId
}

async function authHeaders(): Promise<Record<string, string>> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }

  const accessToken = await getAccessToken()
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`
  }

  if (_activeAccountId) {
    headers['X-Account-Id'] = _activeAccountId
  }

  return headers
}

export interface StreamCallbacks {
  onSources: (sources: SourceChunk[]) => void
  onToken: (content: string) => void
  /** Called after all tokens with only the excerpts Claude actually cited. */
  onSourcesFilter: (sources: SourceChunk[]) => void
  onDone: () => void
  onError: (error: Error) => void
  // Agent-specific callbacks (optional — ignored in regular query mode)
  onToolCall?: (toolName: string, toolInput: Record<string, unknown>) => void
  onToolResult?: (toolName: string, excerptCount: number, resultSummary: string) => void
  onWarning?: (message: string) => void
  /** Fired when Claude has finished tool calls and is composing the final answer. */
  onSynthesizing?: () => void
  /** Fired after every response — contains token counts, cost, and model for the full request. */
  onUsage?: (usage: UsageInfo) => void
  /** Follow-up research suggestions generated from document content the agent encountered. */
  onSuggestions?: (items: string[]) => void
  /** Fired when forced synthesis produced remaining research gaps — enables "Continue Researching?" UI. */
  onContinuationContext?: (context: ContinuationContext) => void
}

/**
 * Custom onopen handler for fetchEventSource.
 *
 * The library's defaultOnOpen only checks content-type, not response.ok — so a
 * 401 response (Content-Type: application/json) throws "Expected content-type to
 * be text/event-stream" instead of a useful error.  This handler surfaces a clear
 * session-expired message for 401/403, and preserves the original content-type
 * check for any other unexpected response.
 */
async function onSseOpen(response: Response): Promise<void> {
  if (response.status === 401 || response.status === 403) {
    throw new Error('Your session has expired. Please refresh the page to continue.')
  }
  if (!response.ok) {
    throw new Error(`Request failed: ${response.status} ${response.statusText}`)
  }
  const contentType = response.headers.get('content-type')
  if (!contentType?.startsWith('text/event-stream')) {
    throw new Error(`Expected content-type to be text/event-stream, Actual: ${contentType}`)
  }
}

function handleSseEvent(payload: SseEvent, callbacks: StreamCallbacks): void {
  if (payload.type === 'sources') {
    callbacks.onSources(payload.sources)
  } else if (payload.type === 'token') {
    callbacks.onToken(payload.content)
  } else if (payload.type === 'sources_filter') {
    callbacks.onSourcesFilter(payload.sources)
  } else if (payload.type === 'error') {
    callbacks.onError(new Error(payload.message))
  } else if (payload.type === 'done') {
    callbacks.onDone()
  } else if (payload.type === 'tool_call') {
    callbacks.onToolCall?.(payload.tool_name, payload.tool_input)
  } else if (payload.type === 'tool_result') {
    callbacks.onToolResult?.(payload.tool_name, payload.excerpt_count, payload.result_summary)
  } else if (payload.type === 'warning') {
    callbacks.onWarning?.(payload.message)
  } else if (payload.type === 'synthesizing') {
    callbacks.onSynthesizing?.()
  } else if (payload.type === 'suggestions') {
    callbacks.onSuggestions?.(payload.items)
  } else if (payload.type === 'continuation_context') {
    callbacks.onContinuationContext?.({
      research_gaps: payload.research_gaps,
      prior_source_chunk_ids: payload.prior_source_chunk_ids,
      queries_run: payload.queries_run,
      turns_used_prior: payload.turns_used_prior,
    })
  } else if (payload.type === 'usage') {
    callbacks.onUsage?.({
      cost_usd: payload.cost_usd,
      prompt_tokens: payload.prompt_tokens,
      completion_tokens: payload.completion_tokens,
      cache_read_tokens: payload.cache_read_tokens,
      cache_write_1h_tokens: payload.cache_write_1h_tokens,
      cache_write_5m_tokens: payload.cache_write_5m_tokens,
      model: payload.model,
    })
  }
}

export async function streamQuery(
  request: QueryRequest,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<void> {
  // Wrap the external signal in our own controller so we can abort after the
  // done event. Without this, fetchEventSource treats the server closing the
  // connection (clean EOF after done) as an SSE reconnect and re-POSTs — which
  // would send a duplicate query.
  const internalAbort = new AbortController()
  signal.addEventListener('abort', () => internalAbort.abort())

  const headers = await authHeaders()

  await fetchEventSource('/api/query?stream=true', {
    method: 'POST',
    headers,
    body: JSON.stringify(request),
    signal: internalAbort.signal,
    openWhenHidden: true,  // prevent tab-switch from aborting and re-POSTing the request
    onopen: onSseOpen,

    onmessage(event) {
      if (!event.data) return
      try {
        const payload = JSON.parse(event.data) as SseEvent
        handleSseEvent(payload, callbacks)
        // Abort immediately after done so fetchEventSource stops and does not
        // reconnect. The resulting AbortError is silently ignored upstream.
        if (payload.type === 'done') internalAbort.abort()
      } catch {
        // Ignore malformed events
      }
    },

    onerror(err) {
      // AbortError is expected after done — stop quietly without surfacing an error.
      if ((err as Error).name === 'AbortError') throw err
      callbacks.onError(err instanceof Error ? err : new Error(String(err)))
      throw err
    },
  })
}

export async function streamAgentQuery(
  request: AgentRequest,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<void> {
  // Same abort-after-done pattern as streamQuery — see comment above.
  const internalAbort = new AbortController()
  signal.addEventListener('abort', () => internalAbort.abort())

  const headers = await authHeaders()

  await fetchEventSource('/api/agent?stream=true', {
    method: 'POST',
    headers,
    body: JSON.stringify(request),
    signal: internalAbort.signal,
    openWhenHidden: true,  // prevent tab-switch from aborting and re-POSTing the request
    onopen: onSseOpen,

    onmessage(event) {
      if (!event.data) return
      try {
        const payload = JSON.parse(event.data) as SseEvent
        handleSseEvent(payload, callbacks)
        if (payload.type === 'done') internalAbort.abort()
      } catch {
        // Ignore malformed events
      }
    },

    onerror(err) {
      if ((err as Error).name === 'AbortError') throw err
      callbacks.onError(err instanceof Error ? err : new Error(String(err)))
      throw err
    },
  })
}
