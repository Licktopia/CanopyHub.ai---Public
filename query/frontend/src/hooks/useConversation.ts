/**
 * Chat conversation state with streaming support for both Query and Agent modes.
 *
 * Message shape is designed with conversation history in mind — the messages[]
 * array can be passed to the backend in Phase 4 with minimal changes.
 *
 * Streaming flow (Query mode):
 *   1. Append user message immediately
 *   2. Append empty assistant message with isStreaming: true
 *   3. Call streamQuery() → sources event → token events → done event
 *   4. Each token is appended via functional setState to avoid stale closure
 *   5. Done → isStreaming: false
 *
 * Streaming flow (Agent mode):
 *   Same as above, plus:
 *   3a. onToolCall → append {toolName, toolInput, done: false} to toolSteps
 *   3b. onToolResult → update last toolSteps entry: done=true, set resultSummary
 *   3c. onWarning → store warning text; MessageBubble renders it as amber banner
 *
 * Persistence: messages are saved to sessionStorage so they survive tab switches
 * and Chrome's Memory Saver (which suspends background tabs). State clears when
 * the tab is closed or the user explicitly starts a new conversation.
 */
import { useState, useCallback, useRef, useEffect } from 'react'
import type { QualityTier, SourceChunk, UsageInfo } from '@/types/api'
import { streamAgentQuery, streamQuery } from '@/api/streaming'

export interface ToolStep {
  toolName: string
  toolInput: Record<string, unknown>
  /** Set by the tool_result event once the tool finishes executing. */
  resultSummary: string
  /** false while the tool is executing, true once we receive the tool_result event. */
  done: boolean
}

export interface Message {
  id: string
  role: 'user' | 'assistant'
  query?: string
  answer?: string
  /** Displayed sources — filtered to only the excerpts Claude cited after streaming. */
  sources?: SourceChunk[]
  /**
   * Original retrieved sources in retrieval order (never replaced after initial set).
   * Used to resolve [Excerpt N] numbers in the answer text — the N refers to the
   * original 1-indexed position, which stays stable even after sources is filtered.
   */
  allSources?: SourceChunk[]
  isStreaming?: boolean
  error?: string
  documentId?: string | null
  bundleId?: string | null
  timestamp: Date
  // Agent-specific fields
  isAgentMode?: boolean
  toolSteps?: ToolStep[]
  warning?: string
  /** True while Claude is composing its final answer (between last tool_result and first token). */
  isSynthesizing?: boolean
  /** Token usage and cost — populated when SHOW_COST_IN_UI=true on the server. */
  usage?: UsageInfo | null
  /** True when the user explicitly stopped streaming before it completed. */
  stopped?: boolean
  /** True between answer completion and sources_filter arrival (citations being parsed). */
  isLoadingCitations?: boolean
}

export interface UseConversation {
  messages: Message[]
  isQuerying: boolean
  sendMessage: (
    queryText: string,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
  ) => void
  stopQuery: () => void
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
      // Mark any in-progress tool steps as done so UI renders them correctly.
      toolSteps: m.toolSteps?.map((s) => ({ ...s, done: true })),
    }))
  } catch {
    return []
  }
}

// Pending call params — queued while another query is in flight.
type PendingCall = [
  queryText: string,
  documentId: string | null | undefined,
  bundleId: string | null | undefined,
  agentMode: boolean,
  documentIds: string[] | null | undefined,
  mentionedDocumentIds: string[] | null | undefined,
]

export function useConversation(): UseConversation {
  const [messages, setMessages] = useState<Message[]>(loadMessages)
  const [isQuerying, setIsQuerying] = useState(false)
  const abortRef = useRef<AbortController | null>(null)
  // Stores args for a queued sendMessage call made while isQuerying was true.
  const pendingRef = useRef<PendingCall | null>(null)
  // Ref copy of isQuerying so sendMessage can read the current value without
  // going stale inside its useCallback closure.
  const isQueryingRef = useRef(false)
  useEffect(() => { isQueryingRef.current = isQuerying }, [isQuerying])
  // Ref copy of messages so sendMessage can read conversation history without
  // going stale inside its useCallback closure (same pattern as isQueryingRef).
  const messagesRef = useRef<Message[]>(messages)
  useEffect(() => { messagesRef.current = messages }, [messages])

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
      documentId?: string | null,
      bundleId?: string | null,
      agentMode = false,
      documentIds?: string[] | null,
      mentionedDocumentIds?: string[] | null,
    ) => {
      // If a query is already running, queue this call and return.
      // It will fire automatically once the current query finishes (onDone/onError).
      // This prevents two agent sessions competing for the same API rate limit.
      if (isQueryingRef.current) {
        pendingRef.current = [queryText, documentId ?? null, bundleId ?? null, agentMode, documentIds ?? null, mentionedDocumentIds ?? null]
        return
      }

      abortRef.current?.abort()
      const abort = new AbortController()
      abortRef.current = abort

      const userId = crypto.randomUUID()
      const assistantId = crypto.randomUUID()

      const userMessage: Message = {
        id: userId,
        role: 'user',
        query: queryText,
        documentId,
        bundleId,
        timestamp: new Date(),
      }

      const assistantMessage: Message = {
        id: assistantId,
        role: 'assistant',
        query: queryText,      // stored so feedback can include the original query
        documentId,            // stored so feedback can identify the scoped document
        bundleId,              // stored so feedback can identify the scoped bundle
        answer: '',
        sources: [],
        isStreaming: true,
        isAgentMode: agentMode,
        toolSteps: agentMode ? [] : undefined,
        timestamp: new Date(),
      }

      setMessages((prev) => [...prev, userMessage, assistantMessage])
      setIsQuerying(true)

      const sharedCallbacks = {
        onSources(sources: SourceChunk[]) {
          setMessages((prev) => {
            // If the agent answered directly from conversation history (no tool
            // calls), the backend emits an empty sources list. Fall back to the
            // most recent prior assistant message that has sources so that
            // [Excerpt N] references in the answer can still be resolved into
            // clickable citation badges.
            const effectiveSources = sources.length > 0 ? sources : (
              [...prev].reverse().find(
                (m) => m.role === 'assistant' && (m.allSources?.length ?? 0) > 0,
              )?.allSources ?? sources
            )
            return prev.map((m) =>
              m.id === assistantId ? { ...m, sources: effectiveSources, allSources: effectiveSources } : m,
            )
          })
        },
        onSourcesFilter(sources: SourceChunk[]) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
              // Merge quoted_text from filtered sources back into allSources
              // so that inline badge clicks (which use allSources) also get
              // the focused quote for PDF highlighting.
              const quoteMap = new Map(
                sources.filter((s) => s.quoted_text).map((s) => [s.chunk_id, s.quoted_text]),
              )
              const allSources = (m.allSources ?? []).map((s) =>
                quoteMap.has(s.chunk_id) ? { ...s, quoted_text: quoteMap.get(s.chunk_id) } : s,
              )
              return { ...m, sources, allSources, isLoadingCitations: false }
            }),
          )
        },
        onToken(content: string) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
              // Once we've entered citation-loading mode, ignore further tokens
              // (they're the <citations> block being streamed as metadata).
              if (m.isLoadingCitations) return m
              const newAnswer = (m.answer ?? '') + content
              // Once <citations> starts streaming, the visible answer is complete.
              // Transition to citation-loading state: answer stops updating, the
              // streaming indicator switches to a citations-loading indicator, and
              // inline badges are disabled until sources_filter arrives.
              if (newAnswer.includes('<citations>')) {
                const cleanAnswer = newAnswer.replace(/<citations>[\s\S]*$/gi, '').trimEnd()
                return {
                  ...m,
                  answer: cleanAnswer,
                  isStreaming: false,
                  isSynthesizing: false,
                  isLoadingCitations: true,
                }
              }
              return { ...m, answer: newAnswer }
            }),
          )
        },
        onDone() {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId ? { ...m, isStreaming: false, isLoadingCitations: false } : m,
            ),
          )
          setIsQuerying(false)
          // Pending call is fired by the useEffect below — do NOT call sendMessage
          // here. At this point isQueryingRef.current is still true (the ref lags
          // the state update by one render cycle), so calling sendMessage would
          // re-queue the pending call instead of executing it.
        },
        onError(err: Error) {
          if (err.name === 'AbortError') return
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? { ...m, isStreaming: false, error: err.message || 'Query failed' }
                : m,
            ),
          )
          setIsQuerying(false)
          // Same as onDone — let the useEffect fire the pending call.
        },
        // Agent-specific callbacks
        onSynthesizing() {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, isSynthesizing: true } : m)),
          )
        },
        onToolCall(toolName: string, toolInput: Record<string, unknown>) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
              // A new tool call means Claude decided to search more — dismiss synthesizing.
              const newStep: ToolStep = { toolName, toolInput, resultSummary: '', done: false }
              return { ...m, isSynthesizing: false, toolSteps: [...(m.toolSteps ?? []), newStep] }
            }),
          )
        },
        onToolResult(_toolName: string, _excerptCount: number, resultSummary: string) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
              const steps = [...(m.toolSteps ?? [])]
              // Find the last pending step (done: false) and mark it complete
              const lastPendingIdx = steps.map((s) => s.done).lastIndexOf(false)
              if (lastPendingIdx >= 0) {
                steps[lastPendingIdx] = { ...steps[lastPendingIdx], resultSummary, done: true }
              }
              return { ...m, toolSteps: steps }
            }),
          )
        },
        onWarning(message: string) {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, warning: message } : m)),
          )
        },
        onUsage(usage: UsageInfo) {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, usage } : m)),
          )
        },
      }

      if (agentMode) {
        // Build conversation history from completed prior turns so the agent has
        // context for follow-up queries. A loose cap of 40 messages (20 Q&A pairs)
        // prevents absurdly large payloads; the backend does precise token-based
        // trimming (CONVERSATION_HISTORY_TOKEN_BUDGET) before sending to the LLM.
        // Uses messagesRef to avoid stale closure.
        const priorMessages = messagesRef.current.filter(
          (m) => !m.isStreaming && !m.error && (m.role === 'user' ? !!m.query : !!m.answer),
        )
        const conversationHistory = priorMessages
          .map((m) => ({
            role: m.role as 'user' | 'assistant',
            content: m.role === 'user' ? (m.query ?? '') : (m.answer ?? ''),
          }))
          .filter((m) => m.content.length > 0)
          .slice(-40)

        // Read quality tier from localStorage (written by TierSelector in QueryBar).
        const qualityTier = (localStorage.getItem('sip-quality-tier') as QualityTier) || undefined

        streamAgentQuery(
          {
            query: queryText,
            document_id: documentId ?? null,
            bundle_id: bundleId ?? null,
            document_ids: documentIds ?? null,
            mentioned_document_ids: mentionedDocumentIds ?? null,
            conversation_history: conversationHistory.length > 0 ? conversationHistory : undefined,
            quality_tier: qualityTier,
          },
          sharedCallbacks,
          abort.signal,
        ).catch((err: unknown) => {
          if (err instanceof Error && err.name === 'AbortError') return
        })
      } else {
        streamQuery(
          {
            query: queryText,
            document_id: documentId ?? null,
            bundle_id: bundleId ?? null,
          },
          sharedCallbacks,
          abort.signal,
        ).catch((err: unknown) => {
          if (err instanceof Error && err.name === 'AbortError') return
        })
      }
    },
    [],
  )

  // Fire any pending queued call once isQuerying is confirmed false.
  // This runs after the render that flushes setIsQuerying(false), so
  // isQueryingRef.current is guaranteed to be false when sendMessage executes.
  useEffect(() => {
    if (!isQuerying) {
      const pending = pendingRef.current
      if (pending) {
        pendingRef.current = null
        sendMessage(...pending)
      }
    }
  }, [isQuerying, sendMessage])

  const stopQuery = useCallback(() => {
    // Abort the in-flight fetch. fetchEventSource throws AbortError which is caught
    // silently in streaming.ts — neither onDone nor onError fires — so we must
    // clean up isQuerying and isStreaming state here directly.
    pendingRef.current = null
    abortRef.current?.abort()
    setIsQuerying(false)
    setMessages((prev) =>
      prev.map((m) =>
        m.isStreaming ? { ...m, isStreaming: false, isSynthesizing: false, stopped: true } : m,
      ),
    )
  }, [])

  const clearConversation = useCallback(() => {
    abortRef.current?.abort()
    pendingRef.current = null
    sessionStorage.removeItem(SESSION_KEY)
    setMessages([])
    setIsQuerying(false)
  }, [])

  return { messages, isQuerying, sendMessage, stopQuery, clearConversation }
}
