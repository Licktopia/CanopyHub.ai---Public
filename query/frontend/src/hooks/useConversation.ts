/**
 * Active conversation state with streaming support and API persistence.
 *
 * Each Q&A turn is persisted to the backend after streaming completes.
 * A new conversation row is created in the DB on the first message of each
 * session. The frontend can also load a previously-saved conversation via
 * loadConversation().
 *
 * Persistence flow:
 *   1. sendMessage() called — if no conversationId, kick off createConversation()
 *      in the background (don't await — streaming starts immediately).
 *   2. Streaming completes (onDone) — await the conversation creation promise,
 *      then POST the completed turn via appendMessage().
 *   3. If it was the first turn, POST /title to generate a Haiku title.
 *   4. refreshTrigger increments — App.tsx fetches the updated conversation list.
 *
 * Streaming flow (Agent mode):
 *   1. Append user message immediately
 *   2. Append empty assistant message with isStreaming: true
 *   3. onToolCall → append {toolName, toolInput, done: false} to toolSteps
 *   4. onToolResult → update last toolSteps entry: done=true, set resultSummary
 *   5. onToken → accumulate answer text; detect <citations> cutoff
 *   6. onSourcesFilter → replace sources, merge quoted_text
 *   7. onDone → isStreaming: false → save turn to DB
 *
 * Queueing: if a query arrives while one is already running, it is held in
 * pendingRef and fired as soon as the current query settles.
 */
import { useState, useCallback, useRef, useEffect } from 'react'
import type { ContinuationContext, QualityTier, SourceChunk, UsageInfo, ConversationDetail } from '@/types/api'
import { streamAgentQuery, streamQuery } from '@/api/streaming'
import {
  createConversation,
  appendMessage,
  generateConversationTitle,
  generateSummary,
} from '@/api/conversations'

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
  /** Follow-up research suggestions from document content the agent encountered. */
  suggestedFollowups?: string[]
  /** Context for resuming research — set when forced synthesis produced remaining gaps. */
  continuationContext?: ContinuationContext
  /** True when the user can click "Continue Researching" on this message. */
  canContinue?: boolean
  /** True when agent hit max_turns and awaits user choice (synthesize or continue). */
  awaitingSynthesisChoice?: boolean
  /** Accumulated state from max_turns_reached — needed for both Synthesize Now and Continue. */
  maxTurnsContext?: { prior_source_chunk_ids: string[], queries_run: string[], turns_used: number, agent_messages?: Record<string, unknown>[], all_sources_json?: Record<string, unknown>[], trace_id?: string }
}

export interface UseConversation {
  messages: Message[]
  conversationId: string | null
  isQuerying: boolean
  /** Increments each time a turn is saved to the DB — watch in App.tsx to refresh sidebar. */
  refreshTrigger: number
  /** True when the API rejected conversation creation with 409 (limit reached). */
  limitReached: boolean
  dismissLimitReached: () => void
  sendMessage: (
    queryText: string,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
    parentBundleId?: string | null,
  ) => void
  stopQuery: () => void
  /** Load a previously-saved conversation. Stops any active streaming. */
  loadConversation: (detail: ConversationDetail) => void
  /** Start a fresh conversation — clears local state without touching the DB. */
  newConversation: () => void
  /** Resume research on a message that was cut short by max turns. */
  continueResearching: (messageId: string) => void
  /** Dismiss the continuation banner on a message (user is satisfied with partial answer). */
  dismissContinuation: (messageId: string) => void
  /** Synthesize answer from collected evidence after max_turns_reached. */
  synthesizeNow: (messageId: string) => void
  /** Continue researching after max_turns_reached (new research round). */
  continueFromChoice: (messageId: string) => void
}

const SESSION_KEY = 'sip-conversation'
const SESSION_CONV_ID_KEY = 'sip-conversation-id'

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

function loadConversationId(): string | null {
  try {
    return sessionStorage.getItem(SESSION_CONV_ID_KEY)
  } catch {
    return null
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
  parentBundleId: string | null | undefined,
]

export function useConversation(): UseConversation {
  const [messages, setMessages] = useState<Message[]>(loadMessages)
  const [conversationId, setConversationId] = useState<string | null>(loadConversationId)
  const [isQuerying, setIsQuerying] = useState(false)
  const [refreshTrigger, setRefreshTrigger] = useState(0)
  const [limitReached, setLimitReached] = useState(false)

  const abortRef = useRef<AbortController | null>(null)
  const pendingRef = useRef<PendingCall | null>(null)

  // Ref copies so callbacks can read current values without stale closures.
  const isQueryingRef = useRef(false)
  useEffect(() => { isQueryingRef.current = isQuerying }, [isQuerying])

  const messagesRef = useRef<Message[]>(messages)
  useEffect(() => { messagesRef.current = messages }, [messages])

  const conversationIdRef = useRef<string | null>(conversationId)
  useEffect(() => { conversationIdRef.current = conversationId }, [conversationId])

  // Stores the continuation context from the most recent forced synthesis — used
  // by continueResearching() to build the follow-up request.
  const continuationContextRef = useRef<ContinuationContext | null>(null)

  // When true, the next sendMessage will add synthesize_only: true to the request.
  // Set by synthesizeNow() and consumed (reset to false) in the agent request builder.
  const synthesizeOnlyRef = useRef(false)

  // Persist messages and conversationId to sessionStorage.
  useEffect(() => {
    if (messages.length === 0) {
      sessionStorage.removeItem(SESSION_KEY)
    } else {
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(messages))
    }
  }, [messages])

  useEffect(() => {
    if (!conversationId) {
      sessionStorage.removeItem(SESSION_CONV_ID_KEY)
    } else {
      sessionStorage.setItem(SESSION_CONV_ID_KEY, conversationId)
    }
  }, [conversationId])

  const sendMessage = useCallback(
    (
      queryText: string,
      documentId?: string | null,
      bundleId?: string | null,
      agentMode = false,
      documentIds?: string[] | null,
      mentionedDocumentIds?: string[] | null,
      parentBundleId?: string | null,
    ) => {
      if (isQueryingRef.current) {
        pendingRef.current = [queryText, documentId ?? null, bundleId ?? null, agentMode, documentIds ?? null, mentionedDocumentIds ?? null, parentBundleId ?? null]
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
        query: queryText,
        documentId,
        bundleId,
        answer: '',
        sources: [],
        isStreaming: true,
        isAgentMode: agentMode,
        toolSteps: agentMode ? [] : undefined,
        timestamp: new Date(),
      }

      // Track whether this is the first turn in a new conversation.
      const priorMessages = messagesRef.current.filter(
        (m) => !m.isStreaming && !m.error && (m.role === 'user' ? !!m.query : !!m.answer),
      )
      const isFirstTurn = priorMessages.length === 0

      setMessages((prev) => [...prev, userMessage, assistantMessage])
      setIsQuerying(true)

      // Accumulators for the completed answer and sources (needed for DB save).
      let answerAccumulator = ''
      let finalSources: SourceChunk[] = []
      let allSourcesAccumulator: SourceChunk[] = []
      let usageAccumulator: UsageInfo | null = null
      let warningAccumulator: string | null = null

      // Kick off conversation creation in background if needed.
      // Streaming starts immediately — we await this only in onDone before saving.
      // Derive the document scope to persist: multi-doc > single-doc > null (bundle).
      const storedDocumentIds: string[] | null =
        documentIds && documentIds.length > 0 ? documentIds
        : documentId ? [documentId]
        : null
      const convIdPromise: Promise<string | null> = conversationIdRef.current
        ? Promise.resolve(conversationIdRef.current)
        : ((): Promise<string | null> => {
            const title = queryText.slice(0, 60)
            return createConversation(title, bundleId ?? null, storedDocumentIds, parentBundleId ?? null)
              .then((id) => {
                conversationIdRef.current = id
                setConversationId(id)
                return id
              })
              .catch((err: unknown) => {
                const status = (err as { response?: { status?: number } })?.response?.status
                if (status === 409) setLimitReached(true)
                return null
              })
          })()

      const qualityTier = (localStorage.getItem('sip-quality-tier') as QualityTier) || undefined

      const sharedCallbacks = {
        onSources(sources: SourceChunk[]) {
          setMessages((prev) => {
            const effectiveSources = sources.length > 0 ? sources : (
              [...prev].reverse().find(
                (m) => m.role === 'assistant' && (m.allSources?.length ?? 0) > 0,
              )?.allSources ?? sources
            )
            allSourcesAccumulator = effectiveSources
            return prev.map((m) =>
              m.id === assistantId ? { ...m, sources: effectiveSources, allSources: effectiveSources } : m,
            )
          })
        },
        onSourcesFilter(sources: SourceChunk[]) {
          finalSources = sources
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
              const quoteMap = new Map(
                sources.filter((s) => s.quoted_text).map((s) => [s.chunk_id, s.quoted_text]),
              )
              const allSources = (m.allSources ?? []).map((s) =>
                quoteMap.has(s.chunk_id) ? { ...s, quoted_text: quoteMap.get(s.chunk_id) } : s,
              )
              allSourcesAccumulator = allSources
              return { ...m, sources, allSources, isLoadingCitations: false }
            }),
          )
        },
        onToken(content: string) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
              if (m.isLoadingCitations) return m
              const newAnswer = (m.answer ?? '') + content
              if (newAnswer.includes('<citations>') || newAnswer.includes('<suggestions>')) {
                const cleanAnswer = newAnswer
                  .replace(/<citations>[\s\S]*$/gi, '')
                  .replace(/<suggestions>[\s\S]*$/gi, '')
                  .trimEnd()
                answerAccumulator = cleanAnswer
                return {
                  ...m,
                  answer: cleanAnswer,
                  isStreaming: false,
                  isSynthesizing: false,
                  isLoadingCitations: true,
                }
              }
              answerAccumulator = newAnswer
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

          // Save turn to DB (fire and forget — don't block UX).
          const finalAnswer = answerAccumulator
          const finalAllSources = allSourcesAccumulator
          const finalUsage = usageAccumulator
          const finalWarning = warningAccumulator
          void convIdPromise.then(async (convId) => {
            if (!convId) return
            // Read tool steps from the latest message state (ref is updated after React commit).
            const finalMsg = messagesRef.current.find((m) => m.id === assistantId)
            const isAwaitingChoice = finalMsg?.awaitingSynthesisChoice ?? false
            const toolStepsForDb = finalMsg?.toolSteps?.map((s) => ({
              tool_name: s.toolName,
              tool_input: s.toolInput,
              result_summary: s.resultSummary,
            })) ?? null
            // Save the message to DB unless it's a max_turns pause with no answer yet
            // (the continuation round will save the full message with the answer).
            if (finalAnswer || !isAwaitingChoice) {
              try {
                await appendMessage(convId, {
                  query: queryText,
                  answer: finalAnswer ?? '',
                  sources: finalSources,
                  all_sources: finalAllSources.length > 0 ? finalAllSources : null,
                  quality_tier: qualityTier ?? null,
                  model: finalUsage?.model ?? null,
                  is_agent_mode: agentMode,
                  tool_steps: toolStepsForDb,
                  usage: finalUsage,
                  warning: finalWarning,
                })
              } catch (err) {
                // Non-fatal — conversation is still usable locally.
                console.warn('Failed to save message to DB (non-fatal):', err)
              }
            }
            // After the first turn: generate a title and an initial summary (background).
            // Refresh twice: once now (placeholder title), once after Haiku title arrives.
            // Generate title even when paused at max_turns (no answer yet) so the
            // conversation is identifiable in the sidebar.
            if (isFirstTurn) {
              void generateConversationTitle(convId)
                .then(() => setRefreshTrigger((t) => t + 1))
                .catch(() => {})
              if (finalAnswer) {
                void generateSummary(convId)
                  .then(() => setRefreshTrigger((t) => t + 1))
                  .catch(() => {})
              }
            }
            setRefreshTrigger((t) => t + 1)
          })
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
        },
        onSynthesizing() {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, isSynthesizing: true } : m)),
          )
        },
        onToolCall(toolName: string, toolInput: Record<string, unknown>) {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m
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
              const lastPendingIdx = steps.map((s) => s.done).lastIndexOf(false)
              if (lastPendingIdx >= 0) {
                steps[lastPendingIdx] = { ...steps[lastPendingIdx], resultSummary, done: true }
              }
              return { ...m, toolSteps: steps }
            }),
          )
        },
        onWarning(message: string) {
          warningAccumulator = message
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, warning: message } : m)),
          )
        },
        onUsage(usage: UsageInfo) {
          usageAccumulator = usage
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, usage } : m)),
          )
        },
        onSuggestions(items: string[]) {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, suggestedFollowups: items } : m)),
          )
        },
        onContinuationContext(context: ContinuationContext) {
          continuationContextRef.current = context
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, continuationContext: context, canContinue: true } : m)),
          )
        },
        onMaxTurnsReached(context: { prior_source_chunk_ids: string[], queries_run: string[], turns_used: number }) {
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, awaitingSynthesisChoice: true, maxTurnsContext: context } : m)),
          )
        },
      }

      if (agentMode) {
        const conversationHistory = priorMessages
          .map((m) => ({
            role: m.role as 'user' | 'assistant',
            content: m.role === 'user' ? (m.query ?? '') : (m.answer ?? ''),
          }))
          .filter((m) => m.content.length > 0)
          .slice(-40)

        const agentRequest: import('@/types/api').AgentRequest = {
            query: queryText,
            document_id: documentId ?? null,
            bundle_id: bundleId ?? null,
            document_ids: documentIds ?? null,
            mentioned_document_ids: mentionedDocumentIds ?? null,
            conversation_history: conversationHistory.length > 0 ? conversationHistory : undefined,
            quality_tier: qualityTier,
        }
        // Attach continuation context if this is a "Continue Researching" or "Synthesize Now" call
        if (continuationContextRef.current) {
          agentRequest.continuation_context = continuationContextRef.current
          continuationContextRef.current = null  // consumed — reset for next call
        }
        // Attach synthesize_only flag if set by synthesizeNow()
        if (synthesizeOnlyRef.current) {
          agentRequest.synthesize_only = true
          synthesizeOnlyRef.current = false  // consumed — reset for next call
        }
        streamAgentQuery(
          agentRequest,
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

  // Fire any queued call once isQuerying is confirmed false.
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
    pendingRef.current = null
    abortRef.current?.abort()
    setIsQuerying(false)
    setMessages((prev) =>
      prev.map((m) =>
        m.isStreaming ? { ...m, isStreaming: false, isSynthesizing: false, stopped: true } : m,
      ),
    )
  }, [])

  /**
   * Load a previously-saved conversation from the API.
   * Stops any active stream and replaces local message state.
   */
  const loadConversation = useCallback((detail: ConversationDetail) => {
    abortRef.current?.abort()
    pendingRef.current = null
    setIsQuerying(false)

    const newMessages: Message[] = detail.messages.flatMap((msg) => [
      {
        id: `${msg.message_id}-user`,
        role: 'user' as const,
        query: msg.query,
        bundleId: detail.bundle_id,
        timestamp: new Date(msg.created_at),
      },
      {
        id: msg.message_id,
        role: 'assistant' as const,
        query: msg.query,
        answer: msg.answer ?? undefined,
        sources: msg.sources ?? undefined,
        allSources: msg.all_sources ?? msg.sources ?? undefined,
        toolSteps: msg.tool_steps?.map((s) => ({
          toolName: (s as Record<string, unknown>).tool_name as string,
          toolInput: (s as Record<string, unknown>).tool_input as Record<string, unknown>,
          resultSummary: (s as Record<string, unknown>).result_summary as string,
          done: true,
        })) ?? undefined,
        usage: msg.usage as UsageInfo | null ?? undefined,
        warning: msg.warning ?? undefined,
        isStreaming: false,
        isAgentMode: msg.is_agent_mode,
        bundleId: detail.bundle_id,
        timestamp: new Date(msg.created_at),
      },
    ])

    conversationIdRef.current = detail.conversation_id
    setConversationId(detail.conversation_id)
    setMessages(newMessages)
  }, [])

  /**
   * Start a fresh conversation — clears local state without touching the DB.
   * The conversation is already persisted; this just resets the UI to empty.
   */
  const newConversation = useCallback(() => {
    abortRef.current?.abort()
    pendingRef.current = null
    conversationIdRef.current = null
    setConversationId(null)
    setMessages([])
    setIsQuerying(false)
    sessionStorage.removeItem(SESSION_KEY)
    sessionStorage.removeItem(SESSION_CONV_ID_KEY)
  }, [])

  const dismissLimitReached = useCallback(() => setLimitReached(false), [])

  /**
   * Resume research on a message that was cut short by max turns.
   * Loads the continuation context from the target message and re-sends the
   * same query with the accumulated research state.
   */
  const continueResearching = useCallback((messageId: string) => {
    const targetMsg = messagesRef.current.find((m) => m.id === messageId)
    if (!targetMsg?.continuationContext) return

    // Stash context — sendMessage will pick it up from the ref
    continuationContextRef.current = targetMsg.continuationContext

    // Mark the target message as no longer continuable
    setMessages((prev) =>
      prev.map((m) => (m.id === messageId ? { ...m, canContinue: false } : m)),
    )

    // Re-send the same query in agent mode with the continuation context
    sendMessage(
      targetMsg.query ?? '',
      targetMsg.documentId,
      targetMsg.bundleId,
      true,  // agentMode
    )
  }, [sendMessage])

  /** Dismiss the continuation banner — user is satisfied with the partial answer. */
  const dismissContinuation = useCallback((messageId: string) => {
    setMessages((prev) =>
      prev.map((m) => (m.id === messageId ? { ...m, canContinue: false } : m)),
    )
  }, [])

  /**
   * Synthesize answer from collected evidence after max_turns_reached.
   * Sends a synthesize_only request with the accumulated sources.
   */
  const synthesizeNow = useCallback((messageId: string) => {
    const targetMsg = messagesRef.current.find((m) => m.id === messageId)
    if (!targetMsg?.maxTurnsContext) return

    const ctx = targetMsg.maxTurnsContext

    // Build continuation_context from maxTurnsContext
    continuationContextRef.current = {
      research_gaps: [],
      prior_source_chunk_ids: ctx.prior_source_chunk_ids,
      queries_run: ctx.queries_run,
      turns_used_prior: ctx.turns_used,
    }

    // Mark as no longer awaiting choice
    setMessages((prev) =>
      prev.map((m) => (m.id === messageId ? { ...m, awaitingSynthesisChoice: false } : m)),
    )

    // Send synthesize_only request — sendMessage will pick up continuationContextRef
    // and we set a flag for the agent request builder to add synthesize_only: true
    synthesizeOnlyRef.current = true
    sendMessage(
      targetMsg.query ?? '',
      targetMsg.documentId,
      targetMsg.bundleId,
      true,  // agentMode
    )
  }, [sendMessage])

  /**
   * Continue researching after max_turns_reached (new research round).
   */
  const continueFromChoice = useCallback((messageId: string) => {
    const targetMsg = messagesRef.current.find((m) => m.id === messageId)
    if (!targetMsg?.maxTurnsContext) return

    const ctx = targetMsg.maxTurnsContext

    // Mark as no longer awaiting choice and resume streaming state
    setMessages((prev) =>
      prev.map((m) => (m.id === messageId ? { ...m, awaitingSynthesisChoice: false, isStreaming: true } : m)),
    )
    setIsQuerying(true)

    // Abort any prior request
    abortRef.current?.abort()
    const abort = new AbortController()
    abortRef.current = abort

    // Build and send continuation request — stream directly into the existing
    // assistant message so new tool calls appear as steps 9, 10, etc.
    const tier = (localStorage.getItem('sip-quality-tier') as import('@/types/api').QualityTier) || undefined
    const agentRequest: import('@/types/api').AgentRequest = {
      query: targetMsg.query ?? '',
      document_id: targetMsg.documentId ?? null,
      bundle_id: targetMsg.bundleId ?? null,
      quality_tier: tier,
      continuation_context: {
        research_gaps: [],
        prior_source_chunk_ids: ctx.prior_source_chunk_ids,
        queries_run: ctx.queries_run,
        turns_used_prior: ctx.turns_used,
        agent_messages: ctx.agent_messages,
        all_sources_json: ctx.all_sources_json,
        trace_id: ctx.trace_id,
      },
    }

    streamAgentQuery(agentRequest, {
      onSources(sources: import('@/types/api').SourceChunk[]) {
        // The backend sends the complete _all_sources list (both rounds combined).
        // Replace rather than merge to avoid duplicate indices that break
        // [Excerpt N] → badge conversion.
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m
            return { ...m, sources, allSources: sources }
          }),
        )
      },
      onSourcesFilter(sources) {
        // Merge quoted_text from cited sources into the full allSources list.
        // Keep allSources intact — the preprocessor needs the full list to
        // resolve [Excerpt N] badges by index.
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m
            const quoteMap = new Map(
              sources.filter((s) => s.quoted_text).map((s) => [s.chunk_id, s.quoted_text]),
            )
            const updatedAllSources = (m.allSources ?? []).map((s) =>
              quoteMap.has(s.chunk_id) ? { ...s, quoted_text: quoteMap.get(s.chunk_id) } : s,
            )
            return { ...m, sources, allSources: updatedAllSources, isLoadingCitations: false }
          }),
        )
      },
      onToken(content) {
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m
            if (m.isLoadingCitations) return m
            const newAnswer = (m.answer ?? '') + content
            if (newAnswer.includes('<citations>') || newAnswer.includes('<suggestions>')) {
              const cleanAnswer = newAnswer
                .replace(/<citations>[\s\S]*$/gi, '')
                .replace(/<suggestions>[\s\S]*$/gi, '')
                .trimEnd()
              return { ...m, answer: cleanAnswer, isStreaming: false, isSynthesizing: false, isLoadingCitations: true }
            }
            return { ...m, answer: newAnswer }
          }),
        )
      },
      onDone() {
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, isStreaming: false, isLoadingCitations: false } : m)),
        )
        setIsQuerying(false)

        // Save the continuation answer to DB and generate summary.
        const convId = conversationIdRef.current
        const finalMsg = messagesRef.current.find((m) => m.id === messageId)
        if (convId && finalMsg?.answer) {
          const toolStepsForDb = finalMsg.toolSteps?.map((s) => ({
            tool_name: s.toolName,
            tool_input: s.toolInput,
            result_summary: s.resultSummary,
          })) ?? null
          void appendMessage(convId, {
            query: targetMsg.query ?? '',
            answer: finalMsg.answer,
            sources: finalMsg.sources ?? [],
            all_sources: (finalMsg.allSources?.length ?? 0) > 0 ? finalMsg.allSources! : null,
            quality_tier: tier ?? null,
            model: finalMsg.usage?.model ?? null,
            is_agent_mode: true,
            tool_steps: toolStepsForDb,
            usage: finalMsg.usage ?? null,
            warning: finalMsg.warning ?? null,
          }).then(() =>
            generateSummary(convId)
              .then(() => setRefreshTrigger((t) => t + 1))
              .catch(() => {}),
          ).catch((err) => console.warn('Failed to save continuation message (non-fatal):', err))
        }
      },
      onError(err) {
        if (err.name === 'AbortError') return
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, isStreaming: false, error: err.message || 'Query failed' } : m)),
        )
        setIsQuerying(false)
      },
      onSynthesizing() {
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, isSynthesizing: true } : m)),
        )
      },
      onToolCall(toolName, toolInput) {
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m
            const newStep: ToolStep = { toolName, toolInput, resultSummary: '', done: false }
            return { ...m, isSynthesizing: false, toolSteps: [...(m.toolSteps ?? []), newStep] }
          }),
        )
      },
      onToolResult(_toolName, _excerptCount, resultSummary) {
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m
            const steps = [...(m.toolSteps ?? [])]
            const lastPendingIdx = steps.map((s) => s.done).lastIndexOf(false)
            if (lastPendingIdx >= 0) {
              steps[lastPendingIdx] = { ...steps[lastPendingIdx], resultSummary, done: true }
            }
            return { ...m, toolSteps: steps }
          }),
        )
      },
      onWarning(message) {
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, warning: message } : m)),
        )
      },
      onUsage(usage) {
        // Aggregate with prior round's usage so the total reflects all research
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== messageId) return m
            const prior = m.usage
            const merged = prior ? {
              cost_usd: prior.cost_usd + usage.cost_usd,
              prompt_tokens: prior.prompt_tokens + usage.prompt_tokens,
              completion_tokens: prior.completion_tokens + usage.completion_tokens,
              cache_read_tokens: prior.cache_read_tokens + usage.cache_read_tokens,
              cache_write_1h_tokens: prior.cache_write_1h_tokens + usage.cache_write_1h_tokens,
              cache_write_5m_tokens: prior.cache_write_5m_tokens + usage.cache_write_5m_tokens,
              model: usage.model,
            } : usage
            return { ...m, usage: merged }
          }),
        )
      },
      onSuggestions(items) {
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, suggestedFollowups: items } : m)),
        )
      },
      onMaxTurnsReached(context) {
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, awaitingSynthesisChoice: true, maxTurnsContext: context } : m)),
        )
      },
    }, abort.signal).catch((err: unknown) => {
      if (err instanceof Error && err.name === 'AbortError') return
    })
  }, [])

  return {
    messages,
    conversationId,
    isQuerying,
    refreshTrigger,
    limitReached,
    dismissLimitReached,
    sendMessage,
    stopQuery,
    loadConversation,
    newConversation,
    continueResearching,
    dismissContinuation,
    synthesizeNow,
    continueFromChoice,
  }
}
