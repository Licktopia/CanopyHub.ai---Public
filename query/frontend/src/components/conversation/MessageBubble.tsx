/**
 * A single message in the conversation thread.
 *
 * User turns: plain query text + optional template label
 * Assistant turns: streamed markdown answer + source panel + error state
 *
 * react-markdown renders the answer with basic typography styles applied
 * via inline className props (no external CSS required).
 *
 * [Excerpt N] markers in the LLM answer are converted to clickable inline
 * badges that open the PDF viewer to the cited page. The preprocessing uses
 * message.allSources (the original retrieval order) so excerpt numbers stay
 * valid even after the displayed sources are filtered.
 */
import { useMemo, useState, useEffect, useLayoutEffect, useRef, type RefObject } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Message, ToolStep } from '@/hooks/useConversation'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { useMediaQuery } from '@/hooks/useMediaQuery'
import { useConfig } from '@/context/ConfigContext'
import { SourcePanel } from '@/components/sources/SourcePanel'
import { preprocessAnswer } from '@/lib/citationPreprocess'
import { submitFeedback } from '@/api/feedback'
import { formatBluebookCitation } from '@/lib/bluebookFormat'
import ContinuationBanner from '@/components/conversation/ContinuationBanner'
import MaxTurnsChoiceBanner from '@/components/conversation/MaxTurnsChoiceBanner'

/** Truncate a string to maxLen, appending … if cut. */
function truncate(s: string, maxLen: number): string {
  return s.length <= maxLen ? s : s.slice(0, maxLen).trimEnd() + '…'
}
import {
  type EngagementPhrase,
  type PhraseType,
  isQuote,
  STATUS_LOG_PHRASES,
  CITATION_LOADING_PHRASES,
  COMPLETION_PHRASES,
  INTERRUPTION_PHRASES,
  MOBILE_STATUS_PHRASES,
  MOBILE_CITATION_LOADING_PHRASES,
  MOBILE_COMPLETION_PHRASES,
  MOBILE_INTERRUPTION_PHRASES,
  buildToolCallSequence,
  buildSynthesisSequence,
  buildMobileToolCallSequence,
  buildMobileSynthesisSequence,
  getPhraseType,
  pickRandom,
} from '@/lib/engagementContent'

interface MessageBubbleProps {
  message: Message
  onContinueResearching?: (messageId: string) => void
  onDismissContinuation?: (messageId: string) => void
  onSynthesizeNow?: (messageId: string) => void
  onContinueFromChoice?: (messageId: string) => void
}

/** Format a message timestamp: just time if today, date + time otherwise. */
function formatMessageTime(date: Date): string {
  const now = new Date()
  const isToday = date.toDateString() === now.toDateString()
  const timeStr = date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
  if (isToday) return timeStr
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ', ' + timeStr
}

const CHUNK_TYPE_STYLE: Record<string, string> = {
  text:               'bg-blue-50   text-blue-700   border-blue-200   hover:bg-blue-100   active:bg-blue-200',
  table:              'bg-amber-50  text-amber-700  border-amber-200  hover:bg-amber-100  active:bg-amber-200',
  table_description:  'bg-amber-50  text-amber-700  border-amber-200  hover:bg-amber-100  active:bg-amber-200',
  figure_description: 'bg-purple-50 text-purple-700 border-purple-200 hover:bg-purple-100 active:bg-purple-200',
}

const EXCEL_BADGE_STYLE = 'bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-100 active:bg-emerald-200'

/** Download an Excel file — the OS opens it in the user's default spreadsheet app. */
async function openExcelFile(documentId: string, documentName: string) {
  const { default: client } = await import('@/api/client')
  const res = await client.get(`/documents/${documentId}/file`, { responseType: 'blob' })
  const url = URL.createObjectURL(res.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = documentName.endsWith('.xlsx') ? documentName : `${documentName}.xlsx`
  a.click()
  URL.revokeObjectURL(url)
}

/** Inline SVG icon representing the chunk type. Sized to sit neatly in the badge. */
function ChunkTypeIcon({ type, isExcel }: { type: string; isExcel?: boolean }) {
  if (isExcel) {
    // Spreadsheet / file icon
    return (
      <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
        <path d="M14 4.5V14a2 2 0 01-2 2H4a2 2 0 01-2-2V2a2 2 0 012-2h5.5L14 4.5zm-3 0A1.5 1.5 0 019.5 3V1H4a1 1 0 00-1 1v12a1 1 0 001 1h8a1 1 0 001-1V4.5h-2z"/>
      </svg>
    )
  }
  if (type === 'table' || type === 'table_description') {
    // Grid / table icon
    return (
      <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
        <path d="M0 2a2 2 0 012-2h12a2 2 0 012 2v12a2 2 0 01-2 2H2a2 2 0 01-2-2V2zm2-1a1 1 0 00-1 1v3h4V1H2zm4 0v4h4V1H6zm5 0v4h3V2a1 1 0 00-1-1h-2zM1 6v3h4V6H1zm4 4H1v3a1 1 0 001 1h3v-4zm1 0v4h4v-4H6zm5 4h2a1 1 0 001-1v-3h-3v4zm3-5V6h-3v3h3zm-9 0V6H6v3H6z"/>
      </svg>
    )
  }
  if (type === 'figure_description') {
    // Image / picture icon
    return (
      <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
        <path d="M6.002 5.5a1.5 1.5 0 11-3 0 1.5 1.5 0 013 0z"/>
        <path d="M2.002 1a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V3a2 2 0 00-2-2h-12zm12 1a1 1 0 011 1v6.5l-3.777-1.947a.5.5 0 00-.577.093l-3.71 3.71-2.66-1.772a.5.5 0 00-.63.062L1.002 12V3a1 1 0 011-1h12z"/>
      </svg>
    )
  }
  // Text / document icon
  return (
    <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
      <path d="M4 1.5H3a2 2 0 00-2 2V14a2 2 0 002 2h10a2 2 0 002-2V3.5a2 2 0 00-2-2h-1v1h1a1 1 0 011 1V14a1 1 0 01-1 1H3a1 1 0 01-1-1V3.5a1 1 0 011-1h1v-1z"/>
      <path d="M9.5 1a.5.5 0 01.5.5v1a.5.5 0 01-.5.5h-3a.5.5 0 01-.5-.5v-1a.5.5 0 01.5-.5h3zm-3-1A1.5 1.5 0 005 1.5v1A1.5 1.5 0 006.5 4h3A1.5 1.5 0 0011 2.5v-1A1.5 1.5 0 009.5 0h-3zM4.5 7a.5.5 0 000 1h7a.5.5 0 000-1h-7zm0 2.5a.5.5 0 000 1h7a.5.5 0 000-1h-7zm0 2.5a.5.5 0 000 1h4a.5.5 0 000-1h-4z"/>
    </svg>
  )
}

/** Icon for a given tool name in the Thinking section. */
function ToolIcon({ toolName }: { toolName: string }) {
  if (toolName === 'query_documents' || toolName === 'query_section') {
    return (
      <svg className="h-3.5 w-3.5 shrink-0 text-blue-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-4.35-4.35M17 11A6 6 0 105 11a6 6 0 0012 0z" />
      </svg>
    )
  }
  if (toolName === 'list_documents') {
    return (
      <svg className="h-3.5 w-3.5 shrink-0 text-slate-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
      </svg>
    )
  }
  // get_document_sections
  return (
    <svg className="h-3.5 w-3.5 shrink-0 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M4 10h16M4 14h16M4 18h16" />
    </svg>
  )
}

/**
 * Renders a plain phrase or a quote, constrained to a single line.
 *
 * The wrapper takes all available flex space (flex-1 min-w-0) and hides overflow.
 * useLayoutEffect measures whether the inner text overflows the wrapper and, if so,
 * scales the font size down proportionally (minimum 9px) before the browser paints.
 * This keeps the phrase and steps counter from being pushed off screen.
 */
function PhraseDisplay({ phrase, className }: { phrase: EngagementPhrase; className?: string }) {
  const wrapperRef = useRef<HTMLSpanElement>(null)
  const contentRef = useRef<HTMLSpanElement>(null)

  useLayoutEffect(() => {
    const wrapper = wrapperRef.current
    const content = contentRef.current
    if (!wrapper || !content) return

    // Reset any previous override so we measure at the natural font size
    content.style.fontSize = ''

    const available = wrapper.clientWidth
    const natural = content.scrollWidth
    if (natural <= available) return

    // Proportional scale-down, clamped to a legible minimum
    const base = parseFloat(getComputedStyle(content).fontSize)
    content.style.fontSize = `${Math.max(6, base * (available / natural))}px`
  }, [phrase])

  const wrapperClass = `min-w-0 overflow-hidden whitespace-nowrap ${className ?? ''}`

  if (isQuote(phrase)) {
    return (
      <span ref={wrapperRef} className={wrapperClass}>
        <span ref={contentRef} className="inline">
          <span className="font-serif italic text-emerald-700">"{phrase.text}"</span>
          <span className="text-slate-400 ml-1.5">— {phrase.author}</span>
        </span>
      </span>
    )
  }

  return (
    <span ref={wrapperRef} className={wrapperClass}>
      <span ref={contentRef} className="font-serif text-emerald-700">{phrase}</span>
    </span>
  )
}

/** Static icon identifying which content pool the current phrase comes from. */
function PhraseIcon({ type }: { type: PhraseType }) {
  const base = 'h-3.5 w-3.5 shrink-0'
  switch (type) {
    case 'educational':
      return (
        <svg className={`${base} text-blue-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 6.042A8.967 8.967 0 006 3.75c-1.052 0-2.062.18-3 .512v14.25A8.987 8.987 0 016 18c2.305 0 4.408.867 6 2.292m0-14.25a8.966 8.966 0 016-2.292c1.052 0 2.062.18 3 .512v14.25A8.987 8.987 0 0018 18a8.967 8.967 0 00-6 2.292m0-14.25v14.25" />
        </svg>
      )
    case 'personality':
      return (
        <svg className={`${base} text-violet-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
        </svg>
      )
    case 'theme_tr':
      return (
        <svg className={`${base} text-green-600`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4L5 14h14L12 4zM12 14v6M9 20h6" />
        </svg>
      )
    case 'theme_rbg':
      return (
        <svg className={`${base} text-purple-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 3v18M5 9h14M5 9L3 15h4M19 9l2 6h-4" />
        </svg>
      )
    case 'theme_muir':
      return (
        <svg className={`${base} text-sky-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M2 18L8 6l4 8 3-5 7 9H2z" />
        </svg>
      )
    case 'theme_leopold':
      return (
        <svg className={`${base} text-emerald-600`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 2C8 8 6 12 6 15a6 6 0 0012 0c0-3-2-7-6-13z" />
        </svg>
      )
    case 'theme_carson':
      return (
        <svg className={`${base} text-teal-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M2 12c1.5-4 3-4 4.5 0s3 4 4.5 0 3-4 4.5 0 3 4 4.5 0" />
        </svg>
      )
    case 'theme_emerson':
      return (
        <svg className={`${base} text-amber-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 3v1M12 20v1M4.22 4.22l.7.7M19.08 19.08l.7.7M3 12h1M20 12h1M4.22 19.78l.7-.7M19.08 4.92l-.7.7M12 7a5 5 0 100 10 5 5 0 000-10z" />
        </svg>
      )
    case 'theme_beyonce':
      return (
        <svg className={`${base} text-yellow-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M2 19l2-9 4 4 4-8 4 8 4-4 2 9H2z" />
        </svg>
      )
    case 'completion':
      return (
        <svg className={`${base} text-emerald-500`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12l2 2 4-4M12 22c5.523 0 10-4.477 10-10S17.523 2 12 2 2 6.477 2 12s4.477 10 10 10z" />
        </svg>
      )
    case 'interruption':
      return (
        <svg className={`${base} text-slate-400`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 9v6M14 9v6M12 22c5.523 0 10-4.477 10-10S17.523 2 12 2 2 6.477 2 12s4.477 10 10 10z" />
        </svg>
      )
    default:
      return null
  }
}

/** Collapsible "Thinking" section showing the agent's tool-calling trace. */
function ThinkingSection({ steps, isStreaming, hasAnswer, stopped, isLoadingCitations }: { steps: ToolStep[]; isStreaming: boolean; hasAnswer: boolean; stopped: boolean; isLoadingCitations: boolean }) {
  const isMobile = useMediaQuery('(max-width: 768px)')

  // Expanded while streaming (live progress), collapsed by default once done.
  const [open, setOpen] = useState(isStreaming)

  // Sync open state: expand when streaming resumes (continuation), collapse when done.
  useMemo(() => {
    if (isStreaming) setOpen(true) // eslint-disable-line react-hooks/set-state-in-render
    else if (!isLoadingCitations) setOpen(false) // eslint-disable-line react-hooks/set-state-in-render
  }, [isStreaming, isLoadingCitations])

  // Resolve pools based on viewport
  const statusPool = isMobile ? MOBILE_STATUS_PHRASES : STATUS_LOG_PHRASES
  const completionPool = isMobile ? MOBILE_COMPLETION_PHRASES : COMPLETION_PHRASES
  const interruptionPool = isMobile ? MOBILE_INTERRUPTION_PHRASES : INTERRUPTION_PHRASES

  // Current phrase shown in header (plain string or Quote)
  const [phrase, setPhrase] = useState<EngagementPhrase>(() => pickRandom(statusPool))
  const [phraseType, setPhraseType] = useState<PhraseType>('status')
  const [fading, setFading] = useState(false)

  // Latch: once synthesis has started it never reverts, even if isSynthesizing prop
  // flickers back to false (e.g. if an onToolCall fires after onSynthesizing).
  const [synthesisActive, setSynthesisActive] = useState(false)

  // Both drawn once at mount; the right one is selected at render time when streaming ends.
  const [completionPhrase] = useState<EngagementPhrase>(() => pickRandom(completionPool))
  const [interruptionPhrase] = useState<string>(() => pickRandom(interruptionPool))

  // Refs — always current values readable inside the interval without stale closures
  const isSynthesizingRef = useRef(false)
  const toolCallSequenceRef = useRef<EngagementPhrase[]>([])
  const toolCallIndexRef = useRef<number>(0)
  const synthesisSequenceRef = useRef<EngagementPhrase[]>([])
  const sequenceIndexRef = useRef<number>(0)
  // Tracks whether the synthesis sequence has been built for this streaming session.
  // Prevents rebuilding (and resetting sequenceIndex) on every isSynthesizing toggle.
  const synthBuiltRef = useRef<boolean>(false)
  const isMobileRef = useRef(isMobile)

  // Sync refs after render so interval callbacks always read current values
  useEffect(() => { isSynthesizingRef.current = synthesisActive }, [synthesisActive])
  useEffect(() => { isMobileRef.current = isMobile }, [isMobile])

  // When synthesis begins: pre-build the synthesis sequence, and
  // immediately switch to a synthesizing phrase without waiting for the 8s tick.
  useEffect(() => {
    if (!synthesisActive) return
    if (!synthBuiltRef.current) {
      synthBuiltRef.current = true
      synthesisSequenceRef.current = isMobileRef.current
        ? buildMobileSynthesisSequence()
        : buildSynthesisSequence()
      sequenceIndexRef.current = 0
    }
    // Immediately show the first item from the pre-built sequence (a synthesizing phrase)
    setFading(true)
    setTimeout(() => {
      const first = synthesisSequenceRef.current[0]
      setPhrase(first)
      setPhraseType(getPhraseType(first))
      setFading(false)
    }, 250)
  }, [synthesisActive])

  // The equalizer latches on the first answer token — the only reliable signal
  // that Claude is actually writing its final answer.
  useEffect(() => {
    if (hasAnswer && !synthesisActive) {
      setSynthesisActive(true)
    }
  }, [hasAnswer, synthesisActive])

  // Switch to a citation loading phrase when entering the citation-loading phase.
  useEffect(() => {
    if (!isLoadingCitations) return
    setFading(true)
    setTimeout(() => {
      setPhrase(pickRandom(isMobileRef.current ? MOBILE_CITATION_LOADING_PHRASES : CITATION_LOADING_PHRASES))
      setPhraseType('citation_loading')
      setFading(false)
    }, 250)
  }, [isLoadingCitations])

  // Single interval tied only to isStreaming. isSynthesizing is read via ref
  // so phase changes are visible immediately without restarting the interval.
  useEffect(() => {
    if (!isStreaming) {
      synthBuiltRef.current = false
      return
    }

    // Streaming just started — reset everything
    synthBuiltRef.current = false
    setSynthesisActive(false)
    const mobile = isMobileRef.current
    toolCallSequenceRef.current = mobile ? buildMobileToolCallSequence() : buildToolCallSequence()
    toolCallIndexRef.current = 0
    setPhrase(pickRandom(mobile ? MOBILE_STATUS_PHRASES : STATUS_LOG_PHRASES))
    setPhraseType('status')
    setFading(false)

    const INTERVAL_MS = 6000
    const FADE_MS = 500

    const id = setInterval(() => {
      if (isSynthesizingRef.current) {
        // First entry into synthesis phase — build sequence once
        if (!synthBuiltRef.current) {
          synthBuiltRef.current = true
          synthesisSequenceRef.current = isMobileRef.current
            ? buildMobileSynthesisSequence()
            : buildSynthesisSequence()
          sequenceIndexRef.current = 0
        }

        // Walk the pre-built synthesis sequence (synth → pool → synth → pool → …)
        setFading(true)
        setTimeout(() => {
          sequenceIndexRef.current = (sequenceIndexRef.current + 1) % synthesisSequenceRef.current.length
          const nextPhrase = synthesisSequenceRef.current[sequenceIndexRef.current]
          setPhrase(nextPhrase)
          setPhraseType(getPhraseType(nextPhrase))
          setFading(false)
        }, FADE_MS)
      } else {
        // Walk the pre-built tool-call sequence (status → pool → status → pool → …)
        setFading(true)
        setTimeout(() => {
          toolCallIndexRef.current = (toolCallIndexRef.current + 1) % toolCallSequenceRef.current.length
          const nextPhrase = toolCallSequenceRef.current[toolCallIndexRef.current]
          setPhrase(nextPhrase)
          setPhraseType(getPhraseType(nextPhrase))
          setFading(false)
        }, FADE_MS)
      }
    }, INTERVAL_MS)

    return () => clearInterval(id)
  }, [isStreaming]) // isSynthesizing intentionally omitted — read via ref

  if (steps.length === 0) return null

  const isActive = isStreaming || isLoadingCitations
  const currentPhrase = isActive ? phrase : (stopped ? interruptionPhrase : completionPhrase)
  const currentPhraseType: PhraseType = isActive ? phraseType : (stopped ? 'interruption' : 'completion')

  return (
    <div className={`mb-2 rounded-lg border border-slate-200 bg-slate-50 text-xs${isActive ? ' sticky top-0 z-10 shadow-sm' : ''}`}>
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-slate-500 hover:text-slate-700"
      >
        <svg
          className={`h-3 w-3 shrink-0 transition-transform ${open ? 'rotate-90' : ''}`}
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
        </svg>

        {/* Animated icons sit outside the fading span so they never fade */}
        {isStreaming && !synthesisActive && (
          <span className="inline-block h-3 w-3 shrink-0 rounded-full border-2 border-dashed border-emerald-500 animate-spin" aria-hidden />
        )}
        {isStreaming && synthesisActive && (
          <span className="flex shrink-0 items-center gap-px h-3.5" aria-hidden>
            <span className="inline-block w-0.5 h-3 origin-bottom rounded-full bg-emerald-500 [animation:equalize_0.8s_ease-in-out_infinite] [animation-delay:0ms]" />
            <span className="inline-block w-0.5 h-3 origin-bottom rounded-full bg-emerald-500 [animation:equalize_0.8s_ease-in-out_infinite] [animation-delay:200ms]" />
            <span className="inline-block w-0.5 h-3 origin-bottom rounded-full bg-emerald-500 [animation:equalize_0.8s_ease-in-out_infinite] [animation-delay:400ms]" />
          </span>
        )}
        {isLoadingCitations && !isStreaming && (
          <span className="relative flex shrink-0 h-3 w-3" aria-hidden>
            <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 animate-ping opacity-75" />
            <span className="relative inline-flex h-3 w-3 rounded-full bg-emerald-500" />
          </span>
        )}

        {/* Phrase + flanking icons fade together */}
        <span className={`flex flex-1 min-w-0 items-center gap-1.5 transition-opacity duration-500 ${fading ? 'opacity-0' : 'opacity-100'}`}>
          {!isActive && (currentPhraseType === 'completion' || currentPhraseType === 'interruption') && (
            <PhraseIcon type={currentPhraseType} />
          )}

          <PhraseDisplay
            phrase={currentPhrase}
            className=""
          />

          {/* Trailing icon — theme/educational/personality icons sit after the phrase */}
          {currentPhraseType !== 'completion' && currentPhraseType !== 'interruption' && (
            <PhraseIcon type={currentPhraseType} />
          )}
        </span>

        {/* Steps counter */}
        <span className="ml-auto shrink-0 text-slate-400">
          ({steps.length} step{steps.length !== 1 ? 's' : ''})
        </span>
      </button>
      {open && (
        <div className="border-t border-slate-200 px-3 py-2 space-y-1.5">
          {(isActive ? steps.slice(-3) : steps).map((step, i) => {
            // During streaming/loading: show last 3 steps; offset so numbers reflect absolute position.
            // After completion: show all steps from the beginning.
            const stepOffset = isActive ? steps.length - Math.min(steps.length, 3) : 0
            const stepNum = stepOffset + i + 1
            return (
              <div key={i} className="flex items-start gap-2">
                <span className="shrink-0 w-4 text-right text-slate-400 font-mono leading-none mt-0.5">
                  {stepNum}.
                </span>
                <ToolIcon toolName={step.toolName} />
                <div className="min-w-0 flex-1">
                  <span className="font-mono text-slate-600">{step.toolName}</span>
                  {step.toolInput.query != null && (
                    <span className="ml-1.5 text-slate-400">
                      "{truncate(String(step.toolInput.query), 60)}"
                    </span>
                  )}
                  {step.toolName === 'get_pages' && step.toolInput.start_page != null && (
                    <span className="ml-1.5 text-slate-400">
                      pp. {String(step.toolInput.start_page)}{(() => {
                        const sp = Number(step.toolInput.start_page)
                        const count = Number(step.toolInput.page_count ?? (step.toolInput.end_page != null ? Number(step.toolInput.end_page) - sp + 1 : 1))
                        const endPage = sp + count - 1
                        return count > 1 ? `–${String(endPage)}` : ''
                      })()}
                    </span>
                  )}
                  {step.toolName === 'get_page' && step.toolInput.page_number != null && (
                    <span className="ml-1.5 text-slate-400">
                      p. {String(step.toolInput.page_number)}
                    </span>
                  )}
                  {step.toolName === 'get_surrounding_context' && step.toolInput.excerpt_number != null && (
                    <span className="ml-1.5 text-slate-400">
                      around excerpt {String(step.toolInput.excerpt_number)}
                    </span>
                  )}
                </div>
                <div className="shrink-0 text-slate-400">
                  {step.done ? (
                    step.resultSummary
                  ) : (
                    <span className="italic">running…</span>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

// preprocessAnswer and buildExcerptLink are imported from @/lib/citationPreprocess

/**
 * Thumbs up/down rating buttons and flag-answer text-selection popover.
 *
 * Rendered below each completed assistant response when ENABLE_FEEDBACK=true.
 * Each interaction immediately submits a feedback record — fire-and-forget.
 *
 * Flag-answer flow:
 *   1. User selects text within the `containerRef` div.
 *   2. A small popover appears above the selection.
 *   3. Clicking "Flag as Answer" submits feedback with the selected text,
 *      using the current thumb rating (defaulting to 'up' if none set).
 */
function FeedbackBar({
  message,
  containerRef,
}: {
  message: Message
  containerRef: RefObject<HTMLDivElement | null>
}) {
  const [rating, setRating] = useState<'up' | 'down' | null>(null)
  const [flaggedAnswer, setFlaggedAnswer] = useState<string | null>(null)
  const [selectionText, setSelectionText] = useState<string | null>(null)
  const [popoverPos, setPopoverPos] = useState<{ top: number; left: number } | null>(null)
  const popoverRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function handleMouseUp(e: MouseEvent) {
      // Clicking the popover itself must not dismiss it
      if (popoverRef.current?.contains(e.target as Node)) return

      const selection = window.getSelection()
      if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
        setSelectionText(null)
        setPopoverPos(null)
        return
      }

      const text = selection.toString().trim()
      if (!text || !containerRef.current) {
        setSelectionText(null)
        setPopoverPos(null)
        return
      }

      const range = selection.getRangeAt(0)
      if (!containerRef.current.contains(range.commonAncestorContainer)) {
        setSelectionText(null)
        setPopoverPos(null)
        return
      }

      const rect = range.getBoundingClientRect()
      setSelectionText(text)
      setPopoverPos({
        top: Math.max(8, rect.top - 40),
        left: rect.left + rect.width / 2,
      })
    }

    function handleMouseDown(e: MouseEvent) {
      if (popoverRef.current?.contains(e.target as Node)) return
      setSelectionText(null)
      setPopoverPos(null)
    }

    document.addEventListener('mouseup', handleMouseUp)
    document.addEventListener('mousedown', handleMouseDown)
    return () => {
      document.removeEventListener('mouseup', handleMouseUp)
      document.removeEventListener('mousedown', handleMouseDown)
    }
  }, [containerRef])

  async function handleThumb(newRating: 'up' | 'down') {
    // Toggle: clicking the active thumb deselects without re-submitting
    if (rating === newRating) {
      setRating(null)
      return
    }
    setRating(newRating)
    try {
      await submitFeedback({
        query: message.query ?? '',
        response: message.answer ?? '',
        document_id: message.documentId ?? null,
        bundle_id: message.bundleId ?? null,
        rating: newRating,
        flagged_answer: flaggedAnswer,
      })
    } catch {
      // Fire-and-forget — don't surface feedback errors to the lawyer
    }
  }

  async function handleFlagAnswer() {
    if (!selectionText) return
    const text = selectionText
    const effectiveRating = rating ?? 'up'
    setFlaggedAnswer(text)
    setSelectionText(null)
    setPopoverPos(null)
    window.getSelection()?.removeAllRanges()
    if (rating === null) setRating(effectiveRating)
    try {
      await submitFeedback({
        query: message.query ?? '',
        response: message.answer ?? '',
        document_id: message.documentId ?? null,
        bundle_id: message.bundleId ?? null,
        rating: effectiveRating,
        flagged_answer: text,
      })
    } catch {
      // Fire-and-forget
    }
  }

  return (
    <>
      {/* Flag-answer selection popover — appears above the selected text */}
      {selectionText && popoverPos && (
        <div
          ref={popoverRef}
          style={{ position: 'fixed', top: popoverPos.top, left: popoverPos.left, transform: 'translateX(-50%)', zIndex: 50 }}
          className="rounded-md bg-slate-800 px-2.5 py-1.5 shadow-lg"
        >
          <button
            onMouseDown={(e) => e.preventDefault()} // keep selection intact
            onClick={handleFlagAnswer}
            className="flex items-center gap-1.5 text-xs text-white hover:text-emerald-300 transition-colors"
          >
            <svg className="h-3 w-3 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3 21v-4m0 0V5a2 2 0 012-2h6.5l1 1H21l-3 6 3 6h-8.5l-1-1H5a2 2 0 00-2 2zm9-13.5V9" />
            </svg>
            Flag as Answer
          </button>
        </div>
      )}

      {/* Feedback bar — thumbs + flagged indicator */}
      <div className="mt-1 flex items-center px-1">
        {flaggedAnswer && (
          <span className="flex items-center gap-1 text-xs text-emerald-600 select-none">
            <svg className="h-3 w-3 shrink-0" fill="currentColor" viewBox="0 0 16 16">
              <path d="M14.778.085A.5.5 0 0115 .5V8a.5.5 0 01-.314.464L14.5 8l.186.464-.003.001-.006.003-.023.009a12.435 12.435 0 01-.397.15c-.264.095-.631.223-1.047.35-.816.252-1.879.523-2.71.523-.847 0-1.548-.28-2.158-.525l-.028-.01C7.68 8.71 7.14 8.5 6.5 8.5c-.7 0-1.638.23-2.437.477A19.626 19.626 0 013 9.342V15.5a.5.5 0 01-1 0V.5a.5.5 0 011 0v.282c.226-.079.496-.17.79-.26C4.606.272 5.67 0 6.5 0c.84 0 1.524.277 2.121.519l.043.018C9.286.788 9.828 1 10.5 1c.7 0 1.638-.23 2.437-.477a19.587 19.587 0 001.349-.476l.019-.007.004-.002h.001"/>
            </svg>
            Answer flagged
          </span>
        )}
        <div className="ml-auto flex items-center gap-0.5">
          <button
            onClick={() => handleThumb('up')}
            className={`rounded p-1 transition-colors ${
              rating === 'up' ? 'text-emerald-600' : 'text-slate-300 hover:text-slate-500'
            }`}
            title="Helpful — answer is in the response"
          >
            <svg className="h-4 w-4" fill={rating === 'up' ? 'currentColor' : 'none'} viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.5}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M14 10h4.764a2 2 0 011.789 2.894l-3.5 7A2 2 0 0115.263 21h-4.017c-.163 0-.326-.02-.485-.06L7 20m7-10V5a2 2 0 00-2-2h-.095c-.5 0-.905.405-.905.905 0 .714-.211 1.412-.608 2.006L7 11v9m7-10h-2M7 20H5a2 2 0 01-2-2v-6a2 2 0 012-2h2.5" />
            </svg>
          </button>
          <button
            onClick={() => handleThumb('down')}
            className={`rounded p-1 transition-colors ${
              rating === 'down' ? 'text-red-500' : 'text-slate-300 hover:text-slate-500'
            }`}
            title="Not helpful — answer is not in the response"
          >
            <svg className="h-4 w-4" fill={rating === 'down' ? 'currentColor' : 'none'} viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.5}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M10 14H5.236a2 2 0 01-1.789-2.894l3.5-7A2 2 0 018.736 3h4.018a2 2 0 01.485.06l3.76.94m-7 10v5a2 2 0 002 2h.095c.5 0 .905-.405.905-.905 0-.714.211-1.412.608-2.006L17 13V4m-7 10h2m5-10h2a2 2 0 012 2v6a2 2 0 01-2 2h-2.5" />
            </svg>
          </button>
        </div>
      </div>
    </>
  )
}

export function MessageBubble({ message, onContinueResearching, onDismissContinuation, onSynthesizeNow, onContinueFromChoice }: MessageBubbleProps) {
  const { openViewer } = usePdfViewer()
  const { feedbackEnabled, showCostInUi } = useConfig()
  const allSources = message.allSources ?? []
  // Ref passed to FeedbackBar so it can detect text selections within the response
  const responseContentRef = useRef<HTMLDivElement>(null)

  const processedAnswer = useMemo(() => {
    const raw = message.answer ?? ''
    return preprocessAnswer(raw, allSources)
    // allSources is set once on the first `sources` SSE event and never changes
    // thereafter, so this effectively re-runs only as new answer tokens arrive.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [message.answer, message.isStreaming, allSources])

  const badgesDisabled = (message.isStreaming ?? false) || (message.isLoadingCitations ?? false)
  // Build a chunk_id → source map from the cited sources list so inline badges
  // can look up the same source object that source cards use — it's the copy that
  // comes directly from the server with quoted_text already set, not the copy in
  // allSources that depends on a client-side quoteMap back-propagation step.
  const citedSources = message.sources ?? []
  const citedByChunkId = useMemo(
    () => new Map(citedSources.filter(s => s.chunk_id).map(s => [s.chunk_id, s])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [message.sources],
  )
  const mdComponents = useMemo(
    () => ({
      // Intercept links whose href is #source-N and render an inline badge
      // that opens the PDF viewer on click. Regular links pass through unchanged.
      a({ href, children }: { href?: string; children?: React.ReactNode }) {
        if (!href?.startsWith('#source-')) {
          return (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {children}
            </a>
          )
        }

        const idx = parseInt(href.slice('#source-'.length), 10) - 1
        if (idx < 0 || idx >= allSources.length) return <>{children}</>

        const baseSource = allSources[idx]
        // Prefer the cited-sources copy — it has quoted_text set directly by the
        // server, identical to what the source card's openViewer call receives.
        // Fall back to allSources[idx] for uncited sources (bare p. X references).
        const source = citedByChunkId.get(baseSource.chunk_id) ?? baseSource
        const isExcel = source.file_format === 'excel'
        const colorCls = isExcel
          ? EXCEL_BADGE_STYLE
          : (CHUNK_TYPE_STYLE[source.chunk_type] ?? CHUNK_TYPE_STYLE.text)
        const citation = !isExcel ? formatBluebookCitation(source) : null
        return (
          <span className="inline-flex items-center align-middle mx-0.5">
            <button
              type="button"
              disabled={badgesDisabled}
              onClick={() => isExcel
                ? void openExcelFile(source.document_id, source.document_name)
                : openViewer(source)
              }
              className={`inline-flex items-center px-1.5 py-0.5 text-xs font-medium border rounded-l whitespace-nowrap transition-colors ${colorCls} ${badgesDisabled ? 'opacity-50 cursor-wait' : 'cursor-pointer'}`}
              title={badgesDisabled ? 'Loading citations…' : isExcel ? `Open spreadsheet — ${source.document_name}` : `Open in PDF viewer — ${source.document_name}`}
            >
              <ChunkTypeIcon type={source.chunk_type} isExcel={isExcel} />
              {children}
            </button>
            {citation && (
              <button
                type="button"
                onClick={async (e) => {
                  e.stopPropagation()
                  try {
                    await navigator.clipboard.writeText(citation)
                  } catch {
                    const ta = document.createElement('textarea')
                    ta.value = citation
                    ta.style.position = 'fixed'
                    ta.style.opacity = '0'
                    document.body.appendChild(ta)
                    ta.select()
                    document.execCommand('copy')
                    document.body.removeChild(ta)
                  }
                }}
                title={citation}
                className={`inline-flex items-center px-1 py-0.5 text-xs border border-l-0 rounded-r transition-colors ${colorCls} opacity-60 hover:opacity-100`}
              >
                <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
                </svg>
              </button>
            )}
          </span>
        )
      },
    }),
    [allSources, citedByChunkId, openViewer, badgesDisabled],
  )

  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[75%]">
          <div className="rounded-2xl bg-[#6B7A2A] px-4 py-2.5 text-sm text-white">
            {message.query}
          </div>
          <p className="mt-0.5 text-right text-[10px] text-slate-400 select-none">
            {formatMessageTime(message.timestamp)}
          </p>
        </div>
      </div>
    )
  }

  // Assistant message
  return (
    <div className="flex justify-start">
      <div className="max-w-[85%] w-full">
        {/* Agent warning banner — shown when max_turns was hit */}
        {message.warning && (
          <div className="mb-2 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700">
            <svg className="mt-0.5 h-3.5 w-3.5 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z" />
            </svg>
            {message.warning}
          </div>
        )}

        {/* Agent "Thinking" section with tool-call trace */}
        {message.isAgentMode && (message.toolSteps?.length ?? 0) > 0 && (
          <ThinkingSection
            steps={message.toolSteps!}
            isStreaming={message.isStreaming ?? false}
            hasAnswer={(message.answer?.length ?? 0) > 0}
            stopped={message.stopped ?? false}
            isLoadingCitations={message.isLoadingCitations ?? false}
          />
        )}

        <div className="relative rounded-2xl bg-white px-4 py-3 shadow-sm ring-1 ring-slate-200 overflow-hidden">
          {/* Brand accent bar on the left edge */}
          <div className="absolute inset-y-0 left-0 w-[3px] rounded-l-2xl bg-[#6B7A2A]/25" />
          {message.error ? (
            <p className="text-sm text-red-600">{message.error}</p>
          ) : (
            <>
              {message.answer ? (
                <div ref={responseContentRef} className="prose prose-sm max-w-none text-slate-800
                  [&_p]:my-1 [&_ul]:my-1 [&_ol]:my-1 [&_li]:my-0.5
                  [&_h1]:text-base [&_h2]:text-sm [&_h3]:text-sm
                  [&_strong]:font-semibold [&_code]:bg-slate-100 [&_code]:px-1 [&_code]:rounded
                  [&_blockquote]:border-l-2 [&_blockquote]:border-slate-300 [&_blockquote]:pl-3 [&_blockquote]:text-slate-600">
                  <ReactMarkdown remarkPlugins={[remarkGfm]} components={mdComponents}>
                    {processedAnswer}
                  </ReactMarkdown>
                </div>
              ) : (message.isStreaming || message.awaitingSynthesisChoice) ? null : (
                <p className="text-sm text-slate-400">No response.</p>
              )}
              {message.isStreaming && (message.answer === '' || !message.answer) && (
                <span className="inline-flex items-center gap-1 py-1">
                  <span className="h-2 w-2 rounded-full bg-[#6B7A2A]/40 animate-bounce [animation-delay:0ms]" />
                  <span className="h-2 w-2 rounded-full bg-[#6B7A2A]/40 animate-bounce [animation-delay:150ms]" />
                  <span className="h-2 w-2 rounded-full bg-[#6B7A2A]/40 animate-bounce [animation-delay:300ms]" />
                </span>
              )}
            </>
          )}
        </div>

        {/* Usage badge — cost + token counts, shown when SHOW_COST_IN_UI=true */}
        {showCostInUi && !message.isStreaming && !message.isLoadingCitations && message.usage != null && (
          <p className="text-xs text-slate-400 font-mono select-none px-1">
            ${message.usage.cost_usd.toFixed(6)}
            {' · '}
            {message.usage.prompt_tokens.toLocaleString()} in
            {' / '}
            {message.usage.completion_tokens.toLocaleString()} out
            {(message.usage.cache_read_tokens > 0 || message.usage.cache_write_1h_tokens > 0 || message.usage.cache_write_5m_tokens > 0) && (
              <> · {message.usage.cache_read_tokens.toLocaleString()}r/{(message.usage.cache_write_1h_tokens + message.usage.cache_write_5m_tokens).toLocaleString()}w cached</>
            )}
          </p>
        )}

        {/* Max turns choice banner — shown when agent hits max_turns, before synthesis */}
        {!message.isStreaming && message.awaitingSynthesisChoice && message.maxTurnsContext && (
          <MaxTurnsChoiceBanner
            turnsUsed={message.maxTurnsContext.turns_used}
            onSynthesize={() => onSynthesizeNow?.(message.id)}
            onContinue={() => onContinueFromChoice?.(message.id)}
          />
        )}

        {/* Continuation banner — shown when forced synthesis produced research gaps */}
        {!message.isStreaming && !message.isLoadingCitations && message.canContinue && message.continuationContext && (
          <ContinuationBanner
            researchGaps={message.continuationContext.research_gaps}
            turnsUsed={message.continuationContext.turns_used_prior}
            onContinue={() => onContinueResearching?.(message.id)}
            onDismiss={() => onDismissContinuation?.(message.id)}
          />
        )}

        {/* Suggested follow-up research questions — clickable chips that populate the query bar */}
        {!message.isStreaming && !message.isLoadingCitations && (message.suggestedFollowups?.length ?? 0) > 0 && (
          <div className="relative mt-3 rounded-xl border border-[#6B7A2A]/15 bg-[#6B7A2A]/[0.03] px-3.5 py-3 overflow-hidden">
            <div className="absolute inset-y-0 left-0 w-[3px] bg-[#6B7A2A]/20 rounded-l-xl" />
            <div className="flex items-center gap-1.5 mb-2">
              <svg className="h-3.5 w-3.5 text-[#6B7A2A]/50" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z" />
              </svg>
              <p className="text-[10px] font-semibold uppercase tracking-wider text-[#6B7A2A]/60">Also in these documents</p>
            </div>
            <div className="space-y-1.5">
              {message.suggestedFollowups!.map((text, i) => (
                <button
                  key={i}
                  className="w-full rounded-lg border border-[#6B7A2A]/10 bg-white/80 px-3 py-2 text-left text-xs text-slate-600 shadow-sm
                    hover:border-[#6B7A2A]/30 hover:bg-white hover:text-slate-800 hover:shadow transition-all cursor-pointer"
                  onClick={() => window.dispatchEvent(new CustomEvent('sip:inject-query', { detail: text }))}
                >
                  {text}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Sources shown below the answer card — after streaming completes (including during citation loading) */}
        {!message.isStreaming && !message.isLoadingCitations && (message.sources?.length ?? 0) > 0 && (
          <SourcePanel sources={message.sources!} allSources={message.allSources ?? []} />
        )}

        {/* Feedback bar — thumbs + flag-answer — shown when ENABLE_FEEDBACK=true */}
        {feedbackEnabled && !message.isStreaming && !message.isLoadingCitations && !message.error && !!message.answer && (
          <FeedbackBar message={message} containerRef={responseContentRef} />
        )}

        {/* Message timestamp — shown after streaming completes */}
        {!message.isStreaming && !message.isLoadingCitations && (
          <p className="mt-0.5 px-1 text-[10px] text-slate-400 select-none">
            {formatMessageTime(message.timestamp)}
          </p>
        )}
      </div>
    </div>
  )
}
