/**
 * Chat conversation state with streaming support.
 *
 * Message shape is designed with conversation history in mind — the messages[]
 * array can be passed to the backend in Phase 4 with minimal changes.
 *
 * Streaming flow:
 *   1. Append user message immediately
 *   2. Append empty assistant message with isStreaming: true
 *   3. Call streamQuery() → sources event → token events → done event
 *   4. Each token is appended via functional setState to avoid stale closure
 *   5. Done → isStreaming: false
 *
 * Persistence: messages are saved to sessionStorage so they survive tab switches
 * and Chrome's Memory Saver (which suspends background tabs). State clears when
 * the tab is closed or the user explicitly starts a new conversation.
 */
import { useState, useCallback, useRef, useEffect } from 'react'
import type { SourceChunk } from '@/types/api'
import { streamQuery } from '@/api/streaming'

export interface Message {
  id: string
  role: 'user' | 'assistant'
  query?: string
  answer?: string
  /** Displayed sources — filtered to only the excerpts Claude cited after streaming completes. */
  sources?: SourceChunk[]
  /**
   * Original retrieved sources in retrieval order (never replaced after initial set).
   * Used to resolve [Excerpt N] numbers in the answer text — the N refers to the
   * original 1-indexed position, which stays stable even after sources is filtered.
   */
  allSources?: SourceChunk[]
  isStreaming?: boolean
  error?: string
  templateKey?: string
  documentId?: string | null
  bundleId?: string | null
  timestamp: Date
}

export interface UseConversation {
  messages: Message[]
  isQuerying: boolean
  sendMessage: (
    queryText: string,
    templateKey?: string,
    templateParams?: Record<string, string>,
    documentId?: string | null,
    bundleId?: string | null,
  ) => void
  clearConversation: () => void
}

const SESSION_KEY = 'sip-conversation'

function loadMessages(): Message[] {
  try {
    const stored = sessionStorage.getItem(SESSION_KEY)
    if (!stored) return []
    const parsed = JSON.parse(stored) as Message[]
    return parsed.map((m) => ({
      ...m,
      timestamp: new Date(m.timestamp),
      // Any message that was mid-stream when the page died should be marked done.
      isStreaming: false,
    }))
  } catch {
    return []
  }
}

export function useConversation(): UseConversation {
  const [messages, setMessages] = useState<Message[]>(loadMessages)
  const [isQuerying, setIsQuerying] = useState(false)
  const abortRef = useRef<AbortController | null>(null)

  // Persist messages to sessionStorage whenever they change.
  useEffect(() => {
    if (messages.length === 0) {
      sessionStorage.removeItem(SESSION_KEY)
    } else {
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(messages))
    }
  }, [messages])

  const sendMessage = useCallback(
    (
      queryText: string,
      templateKey?: string,
      templateParams?: Record<string, string>,
      documentId?: string | null,
      bundleId?: string | null,
    ) => {
      // Cancel any in-flight request
      abortRef.current?.abort()
      const abort = new AbortController()
      abortRef.current = abort

      const userId = crypto.randomUUID()
      const assistantId = crypto.randomUUID()

      // Append user message immediately so the UI feels responsive
      const userMessage: Message = {
        id: userId,
        role: 'user',
        query: queryText,
        templateKey,
        documentId,
        bundleId,
        timestamp: new Date(),
      }

      // Append empty assistant message with streaming placeholder
      const assistantMessage: Message = {
        id: assistantId,
        role: 'assistant',
        answer: '',
        sources: [],
        isStreaming: true,
        timestamp: new Date(),
      }

      setMessages((prev) => [...prev, userMessage, assistantMessage])
      setIsQuerying(true)

      streamQuery(
        {
          query: queryText,
          template_key: templateKey ?? null,
          template_params: templateParams ?? {},
          document_id: documentId ?? null,
          bundle_id: bundleId ?? null,
        },
        {
          onSources(sources) {
            // Store as both the displayed set and the stable lookup table.
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, sources, allSources: sources } : m,
              ),
            )
          },
          onSourcesFilter(sources) {
            // Only update the displayed set — allSources stays as the original
            // retrieval order so [Excerpt N] indices in the answer remain valid.
            setMessages((prev) =>
              prev.map((m) => (m.id === assistantId ? { ...m, sources } : m)),
            )
          },
          onToken(content) {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, answer: (m.answer ?? '') + content } : m,
              ),
            )
          },
          onDone() {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, isStreaming: false } : m,
              ),
            )
            setIsQuerying(false)
          },
          onError(err) {
            if (err.name === 'AbortError') return
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId
                  ? { ...m, isStreaming: false, error: err.message || 'Query failed' }
                  : m,
              ),
            )
            setIsQuerying(false)
          },
        },
        abort.signal,
      ).catch((err: unknown) => {
        if (err instanceof Error && err.name === 'AbortError') return
        // Error is handled in onError callback above
      })
    },
    [],
  )

  const clearConversation = useCallback(() => {
    abortRef.current?.abort()
    sessionStorage.removeItem(SESSION_KEY)
    setMessages([])
    setIsQuerying(false)
  }, [])

  return { messages, isQuerying, sendMessage, clearConversation }
}
