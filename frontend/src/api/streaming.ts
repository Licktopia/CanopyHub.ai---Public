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
import type { QueryRequest, SourceChunk, SseEvent } from '@/types/api'

export interface StreamCallbacks {
  onSources: (sources: SourceChunk[]) => void
  onToken: (content: string) => void
  /** Called after all tokens with only the excerpts Claude actually cited. */
  onSourcesFilter: (sources: SourceChunk[]) => void
  onDone: () => void
  onError: (error: Error) => void
}

export async function streamQuery(
  request: QueryRequest,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<void> {
  await fetchEventSource('/api/query?stream=true', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
    signal,

    onmessage(event) {
      if (!event.data) return
      try {
        const payload = JSON.parse(event.data) as SseEvent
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
        }
      } catch {
        // Ignore malformed events
      }
    },

    onerror(err) {
      callbacks.onError(err instanceof Error ? err : new Error(String(err)))
      // Returning without re-throwing stops the retry loop
      throw err
    },
  })
}
