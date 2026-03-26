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
import { fetchAuthSession } from '@aws-amplify/auth'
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
  /** Fired when agent hits max_turns on a continuation-eligible tier — enables choice UI. */
  onMaxTurnsReached?: (context: { prior_source_chunk_ids: string[], queries_run: string[], turns_used: number, agent_messages?: Record<string, unknown>[], all_sources_json?: Record<string, unknown>[], trace_id?: string }) => void
}

/**
 * Sentinel error thrown when the SSE open gets a 401/403 so the caller can
 * distinguish an expired-token failure from other errors and retry.
 */
class TokenExpiredError extends Error {
  constructor() {
    super('Token expired')
    this.name = 'TokenExpiredError'
  }
}

/**
 * Custom onopen handler for fetchEventSource.
 *
 * The library's defaultOnOpen only checks content-type, not response.ok — so a
 * 401 response (Content-Type: application/json) throws "Expected content-type to
 * be text/event-stream" instead of a useful error.  This handler throws a
 * TokenExpiredError on 401/403 so the caller can force-refresh and retry.
 */
async function onSseOpen(response: Response): Promise<void> {
  if (response.status === 401 || response.status === 403) {
    throw new TokenExpiredError()
  }
  if (!response.ok) {
    throw new Error(`Request failed: ${response.status} ${response.statusText}`)
  }
  const contentType = response.headers.get('content-type')
  if (!contentType?.startsWith('text/event-stream')) {
    throw new Error(`Expected content-type to be text/event-stream, Actual: ${contentType}`)
  }
}

/**
 * Force-refresh the Cognito session and return updated auth headers.
 * Returns null if the refresh fails (e.g. refresh token also expired).
 */
async function refreshAuthHeaders(): Promise<Record<string, string> | null> {
  try {
    const refreshed = await fetchAuthSession({ forceRefresh: true })
    const newToken = refreshed.tokens?.accessToken?.toString()
    if (!newToken) return null

    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${newToken}`,
    }
    if (_activeAccountId) {
      headers['X-Account-Id'] = _activeAccountId
    }
    return headers
  } catch {
    return null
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
  } else if (payload.type === 'max_turns_reached') {
    callbacks.onMaxTurnsReached?.({
      prior_source_chunk_ids: payload.prior_source_chunk_ids,
      queries_run: payload.queries_run,
      turns_used: payload.turns_used,
      agent_messages: payload.agent_messages,
      all_sources_json: payload.all_sources_json,
      trace_id: payload.trace_id,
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
  await streamWithRetry('/api/query?stream=true', request, callbacks, signal)
}

export async function streamAgentQuery(
  request: AgentRequest,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<void> {
  await streamWithRetry('/api/agent?stream=true', request, callbacks, signal)
}

/**
 * Shared SSE streaming logic with automatic token refresh on 401/403.
 *
 * On a TokenExpiredError (expired Cognito token), force-refreshes the session
 * and retries the request once — mirroring the axios 401 retry in client.ts.
 * The user never sees "session expired" for a stale 1-hour access token as long
 * as the Cognito refresh token (30-day default) is still valid.
 */
async function streamWithRetry(
  url: string,
  request: QueryRequest | AgentRequest,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<void> {
  const doStream = async (headers: Record<string, string>): Promise<void> => {
    // Wrap the external signal in our own controller so we can abort after the
    // done event. Without this, fetchEventSource treats the server closing the
    // connection (clean EOF after done) as an SSE reconnect and re-POSTs — which
    // would send a duplicate query.
    const internalAbort = new AbortController()
    signal.addEventListener('abort', () => internalAbort.abort())

    await fetchEventSource(url, {
      method: 'POST',
      headers,
      body: JSON.stringify(request),
      signal: internalAbort.signal,
      openWhenHidden: true, // prevent tab-switch from aborting and re-POSTing the request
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
        // TokenExpiredError must propagate to streamWithRetry's catch block for
        // silent refresh — don't surface it to the UI as an error.
        if (err instanceof TokenExpiredError) throw err
        callbacks.onError(err instanceof Error ? err : new Error(String(err)))
        throw err
      },
    })
  }

  // First attempt with current token
  const headers = await authHeaders()
  try {
    await doStream(headers)
  } catch (err) {
    if (err instanceof TokenExpiredError) {
      // One-shot retry: force-refresh the Cognito session and try again.
      const freshHeaders = await refreshAuthHeaders()
      if (freshHeaders) {
        await doStream(freshHeaders)
        return
      }
      // Refresh failed — redirect to login (same as client.ts)
      const { LANDING_URL } = await import('@/auth/cognitoConfig')
      window.location.href = `${LANDING_URL}?redirect=${encodeURIComponent(window.location.href)}#/login`
      return
    }
    throw err
  }
}
