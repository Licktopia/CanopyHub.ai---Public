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
import { useMemo, useState, useEffect, useLayoutEffect, useRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Message, ToolStep } from '@/hooks/useConversation'
import type { SourceChunk } from '@/types/api'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { SourcePanel } from '@/components/sources/SourcePanel'
import {
  type EngagementPhrase,
  type PhraseType,
  isQuote,
  STATUS_LOG_PHRASES,
  SYNTHESIZING_PHRASES,
  COMPLETION_PHRASES,
  INTERRUPTION_PHRASES,
  buildToolCallSequence,
  buildSynthesisSequence,
  getPhraseType,
  pickRandom,
} from '@/lib/engagementContent'

interface MessageBubbleProps {
  message: Message
}

const TEMPLATE_LABELS: Record<string, string> = {
  four_factor_analysis: 'Four-Factor Analysis',
  bart_determination: 'BART Determination',
  reasonable_progress: 'Reasonable Progress',
  facility_overview: 'Facility Overview',
  epa_proposal: 'EPA Proposal',
  response_to_comments: 'Response to Comments',
}

/**
 * Replace every [Excerpt N] marker with a markdown link [label](#source-N).
 *
 * The label is built from the source's printed page numbers and section title,
 * e.g. "p. 47 · Four-Factor Analysis". The #source-N href is intercepted by
 * the custom <a> renderer to open the PDF viewer instead of navigating.
 *
 * Uses `allSources` (the original, pre-filter retrieval order) so that the
 * 1-indexed N in [Excerpt N] always maps to the correct SourceChunk even
 * after the displayed sources list has been filtered down.
 */
const CHUNK_TYPE_LABEL: Record<string, string> = {
  table:             'Table',
  table_description: 'Table',
  figure_description: 'Figure',
}

/**
 * Extract the table identifier (e.g. "Table 6.4-1") from chunk text.
 *
 * Two sources:
 *  - table_description chunks: text starts with the label directly, e.g.
 *    "Table 6.6-1. Controls Selected for Hawaii..."
 *  - table chunks (pdfplumber markdown): the table number often appears in the
 *    first merged-header row, e.g. "| Table 6.4-1 Summary of... | | |"
 *
 * Returns null when no numbered table reference is found, so callers can fall
 * back to the generic "Table" label.
 */
function extractTableNumber(text: string): string | null {
  const m = text.match(/\bTable\s+\d+(?:[.\-]\d+)*/i)
  return m ? m[0] : null
}

const CHUNK_TYPE_STYLE: Record<string, string> = {
  text:               'bg-blue-50   text-blue-700   border-blue-200   hover:bg-blue-100   active:bg-blue-200',
  table:              'bg-amber-50  text-amber-700  border-amber-200  hover:bg-amber-100  active:bg-amber-200',
  table_description:  'bg-amber-50  text-amber-700  border-amber-200  hover:bg-amber-100  active:bg-amber-200',
  figure_description: 'bg-purple-50 text-purple-700 border-purple-200 hover:bg-purple-100 active:bg-purple-200',
}

/** Inline SVG icon representing the chunk type. Sized to sit neatly in the badge. */
function ChunkTypeIcon({ type }: { type: string }) {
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

/** Truncate a string to maxLen, appending … if cut. */
function truncate(s: string, maxLen: number): string {
  return s.length <= maxLen ? s : s.slice(0, maxLen).trimEnd() + '…'
}

/** Icon for a given tool name in the Thinking section. */
function ToolIcon({ toolName }: { toolName: string }) {
  if (toolName === 'query_documents') {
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
 * This keeps the turbulence meter and steps counter from being pushed off screen.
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
    content.style.fontSize = `${Math.max(9, base * (available / natural))}px`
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
function ThinkingSection({ steps, isStreaming, hasAnswer, stopped }: { steps: ToolStep[]; isStreaming: boolean; hasAnswer: boolean; stopped: boolean }) {
  // Expanded while streaming (live progress), collapsed by default once done.
  const [open, setOpen] = useState(isStreaming)

  // Sync open state when streaming ends
  useMemo(() => {
    if (!isStreaming) setOpen(false)
  }, [isStreaming]) // eslint-disable-line react-hooks/exhaustive-deps

  // Current phrase shown in header (plain string or Quote)
  const [phrase, setPhrase] = useState<EngagementPhrase>(() => pickRandom(STATUS_LOG_PHRASES))
  const [phraseType, setPhraseType] = useState<PhraseType>('status')
  const [fading, setFading] = useState(false)

  // Latch: once synthesis has started it never reverts, even if isSynthesizing prop
  // flickers back to false (e.g. if an onToolCall fires after onSynthesizing).
  const [synthesisActive, setSynthesisActive] = useState(false)

  // Both drawn once at mount; the right one is selected at render time when streaming ends.
  const [completionPhrase] = useState<EngagementPhrase>(() => pickRandom(COMPLETION_PHRASES))
  const [interruptionPhrase] = useState<string>(() => pickRandom(INTERRUPTION_PHRASES))

  // Refs — always current values readable inside the interval without stale closures
  const isSynthesizingRef = useRef(false)
  // The ref uses the latched value (first-token signal) so phrase-rotation switches
  // to the synthesis sequence only when Claude is actually writing the final answer.
  isSynthesizingRef.current = synthesisActive

  const toolCallSequenceRef = useRef<EngagementPhrase[]>([])
  const toolCallIndexRef = useRef<number>(0)
  const synthesisSequenceRef = useRef<EngagementPhrase[]>([])
  const sequenceIndexRef = useRef<number>(0)
  // Alternates between pool (false) and synthesizing phrases (true) each tick
  const synthesisSlotRef = useRef<boolean>(false)
  // Tracks whether the synthesis sequence has been built for this streaming session.
  // Prevents rebuilding (and resetting sequenceIndex) on every isSynthesizing toggle.
  const synthBuiltRef = useRef<boolean>(false)

  // When synthesis begins: clear turbulence, pre-build the synthesis sequence, and
  // immediately switch to a synthesizing phrase without waiting for the 8s tick.
  useEffect(() => {
    if (!synthesisActive) return
    if (!synthBuiltRef.current) {
      synthBuiltRef.current = true
      synthesisSequenceRef.current = buildSynthesisSequence()
      sequenceIndexRef.current = 0
    }
    // After the immediate synthesizing phrase, the next interval tick should pick from pool
    synthesisSlotRef.current = false
    if (SYNTHESIZING_PHRASES.length > 0) {
      setFading(true)
      setTimeout(() => {
        setPhrase(pickRandom(SYNTHESIZING_PHRASES))
        setPhraseType('synthesizing')
        setFading(false)
      }, 250)
    }
  }, [synthesisActive])

  // The equalizer latches on the first answer token — the only reliable signal
  // that Claude is actually writing its final answer.
  useEffect(() => {
    if (hasAnswer && !synthesisActive) {
      setSynthesisActive(true)
    }
  }, [hasAnswer, synthesisActive])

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
    toolCallSequenceRef.current = buildToolCallSequence()
    toolCallIndexRef.current = 0
    setPhrase(pickRandom(STATUS_LOG_PHRASES))  // position 0 is a status slot — pick randomly
    setPhraseType('status')
    setFading(false)

    const INTERVAL_MS = 8000
    const FADE_MS = 500

    const id = setInterval(() => {
      if (isSynthesizingRef.current) {
        // First entry into synthesis phase — build sequence once
        if (!synthBuiltRef.current) {
          synthBuiltRef.current = true
          synthesisSequenceRef.current = buildSynthesisSequence()
          sequenceIndexRef.current = 0
        }

        // Alternate: pool pick (false) → synthesizing pick (true) → pool → …
        const wantSynth = synthesisSlotRef.current
        synthesisSlotRef.current = !synthesisSlotRef.current
        setFading(true)
        setTimeout(() => {
          const picked = wantSynth && SYNTHESIZING_PHRASES.length > 0
            ? pickRandom(SYNTHESIZING_PHRASES)
            : pickRandom(synthesisSequenceRef.current)
          setPhrase(picked)
          setPhraseType(getPhraseType(picked))
          setFading(false)
        }, FADE_MS)
      } else {
        // tool_calls phase — alternate status (random pick) / non-status (sequential)
        setFading(true)
        setTimeout(() => {
          toolCallIndexRef.current = (toolCallIndexRef.current + 1) % toolCallSequenceRef.current.length
          const isStatusSlot = toolCallIndexRef.current % 2 === 0
          const nextPhrase = isStatusSlot
            ? pickRandom(STATUS_LOG_PHRASES)
            : toolCallSequenceRef.current[toolCallIndexRef.current]
          setPhrase(nextPhrase)
          setPhraseType(isStatusSlot ? 'status' : getPhraseType(nextPhrase))
          setFading(false)
        }, FADE_MS)
      }
    }, INTERVAL_MS)

    return () => clearInterval(id)
  }, [isStreaming]) // isSynthesizing intentionally omitted — read via ref

  if (steps.length === 0) return null

  const currentPhrase = isStreaming ? phrase : (stopped ? interruptionPhrase : completionPhrase)
  const currentPhraseType: PhraseType = isStreaming ? phraseType : (stopped ? 'interruption' : 'completion')

  return (
    <div className={`mb-2 rounded-lg border border-slate-200 bg-slate-50 text-xs${isStreaming ? ' sticky top-0 z-10 shadow-sm' : ''}`}>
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
          <span className="inline-block h-3 w-3 shrink-0 rounded-full border-2 border-slate-200 border-t-emerald-500 animate-spin" aria-hidden />
        )}
        {isStreaming && synthesisActive && (
          <span className="flex shrink-0 items-center gap-px h-3.5" aria-hidden>
            <span className="inline-block w-0.5 h-3 origin-bottom rounded-full bg-emerald-500 [animation:equalize_0.8s_ease-in-out_infinite] [animation-delay:0ms]" />
            <span className="inline-block w-0.5 h-3 origin-bottom rounded-full bg-emerald-500 [animation:equalize_0.8s_ease-in-out_infinite] [animation-delay:200ms]" />
            <span className="inline-block w-0.5 h-3 origin-bottom rounded-full bg-emerald-500 [animation:equalize_0.8s_ease-in-out_infinite] [animation-delay:400ms]" />
          </span>
        )}

        {/* Phrase + flanking icons fade together */}
        <span className={`flex flex-1 min-w-0 items-center gap-1.5 transition-opacity duration-500 ${fading ? 'opacity-0' : 'opacity-100'}`}>
          {!isStreaming && (currentPhraseType === 'completion' || currentPhraseType === 'interruption') && (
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
          {(isStreaming ? steps.slice(-3) : steps).map((step, i) => {
            // During streaming: show last 3 steps; offset so numbers reflect absolute position.
            // After completion: show all steps from the beginning.
            const stepOffset = isStreaming ? steps.length - Math.min(steps.length, 3) : 0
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

function buildExcerptLink(numStr: string, allSources: SourceChunk[]): string {
  const idx = parseInt(numStr, 10) - 1
  if (idx < 0 || idx >= allSources.length) return `[Excerpt ${numStr}]`

  const source = allSources[idx]

  const pagePart = source.page_numbers?.length
    ? `p. ${source.page_numbers[0]}`
    : ''

  // For tables, prefer the specific table number from chunk text (e.g. "Table 6.4-1")
  // so the badge distinguishes tables on the same page. For figures and text, use the
  // generic type label or section title respectively.
  let sectionPart: string
  if (source.chunk_type === 'table' || source.chunk_type === 'table_description') {
    sectionPart = extractTableNumber(source.text) ?? CHUNK_TYPE_LABEL[source.chunk_type]
  } else {
    const typeLabel = CHUNK_TYPE_LABEL[source.chunk_type]
    sectionPart = typeLabel ?? truncate(source.section_title ?? '', 35)
  }

  let label: string
  if (pagePart && sectionPart) {
    label = `${pagePart} · ${sectionPart}`
  } else if (pagePart) {
    label = pagePart
  } else if (sectionPart) {
    label = sectionPart
  } else {
    label = `Excerpt ${numStr}`
  }

  return `[${label}](#source-${numStr})`
}

function preprocessAnswer(answer: string, allSources: SourceChunk[]): string {
  // Pass 1: normalize markdown links the model emits with a #source-N href,
  //   e.g. [p. 385 · TSD for CSP No. 0235-01-C](#source-1)
  // Also handles the double-bracket form [label]](#source-N) — an extra ]
  // before ( that the model sometimes emits when it writes both a display label
  // and an anchor in the same token, confusing the markdown parser.
  // Converting them here avoids relying on the markdown renderer to produce an
  // <a> that the custom renderer intercepts — which breaks whenever nested
  // brackets confuse the markdown parser.
  let result = answer.replace(/\[([^\]]*)\]\]?\(#source-(\d+)\)/g, (_match, _label, numStr: string) =>
    buildExcerptLink(numStr, allSources),
  )

  // Pass 2: match canonical [Excerpt N] and deviant forms the LLM occasionally produces:
  //   [Excerpts N, M, P]     — plural with multiple comma-separated numbers
  //   [Excerpt N, Pages X-Y] — single with trailing page info
  //   [Excerpt N, O]         — comma-separated numbers without "Excerpts" plural
  //   [Excerpts N and M]     — "and"-separated numbers
  //   [Excerpt N/M]          — slash-separated numbers
  // Strategy: capture ALL content inside the brackets after "Excerpt(s) ",
  // extract every digit sequence, filter to valid 1-based excerpt indices,
  // and render one clickable badge per excerpt.
  result = result.replace(/\[Excerpts?\s+([^\]]+)\]/gi, (_match, bracketContent: string) => {
    const nums = (bracketContent.match(/\d+/g) ?? []).filter(n => {
      const idx = parseInt(n, 10) - 1
      return idx >= 0 && idx < allSources.length
    })
    if (nums.length === 0) return _match
    return nums.map((n) => buildExcerptLink(n, allSources)).join(' ')
  })

  // Pass 3: convert any remaining standalone (#source-N) anchors that are NOT
  // immediately preceded by ] (which would mean they're already part of a
  // [label](#source-N) link and handled above). The model occasionally emits
  // bare (#source-N) references without a label bracket.
  result = result.replace(/(?<!\])\(#source-(\d+)\)/g, (_match, numStr: string) =>
    buildExcerptLink(numStr, allSources),
  )

  return result
}

export function MessageBubble({ message }: MessageBubbleProps) {
  const { openViewer } = usePdfViewer()
  const allSources = message.allSources ?? []

  const processedAnswer = useMemo(
    () => preprocessAnswer(message.answer ?? '', allSources),
    // allSources is set once on the first `sources` SSE event and never changes
    // thereafter, so this effectively re-runs only as new answer tokens arrive.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [message.answer, allSources],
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

        const source = allSources[idx]
        const colorCls = CHUNK_TYPE_STYLE[source.chunk_type] ?? CHUNK_TYPE_STYLE.text
        return (
          <button
            type="button"
            onClick={() => openViewer(source)}
            className={`inline-flex items-center px-1.5 py-0.5 text-xs font-medium border rounded cursor-pointer whitespace-nowrap align-middle mx-0.5 transition-colors ${colorCls}`}
            title={`Open in PDF viewer — ${source.document_name}`}
          >
            <ChunkTypeIcon type={source.chunk_type} />
            {children}
          </button>
        )
      },
    }),
    [allSources, openViewer],
  )

  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[75%]">
          {message.templateKey && (
            <p className="mb-1 text-right text-xs text-slate-400">
              Template: {TEMPLATE_LABELS[message.templateKey] ?? message.templateKey}
            </p>
          )}
          <div className="rounded-2xl bg-[#6B7A2A] px-4 py-2.5 text-sm text-white">
            {message.query}
          </div>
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
                <div className="prose prose-sm max-w-none text-slate-800
                  [&_p]:my-1 [&_ul]:my-1 [&_ol]:my-1 [&_li]:my-0.5
                  [&_h1]:text-base [&_h2]:text-sm [&_h3]:text-sm
                  [&_strong]:font-semibold [&_code]:bg-slate-100 [&_code]:px-1 [&_code]:rounded
                  [&_blockquote]:border-l-2 [&_blockquote]:border-slate-300 [&_blockquote]:pl-3 [&_blockquote]:text-slate-600">
                  <ReactMarkdown remarkPlugins={[remarkGfm]} components={mdComponents}>
                    {processedAnswer}
                  </ReactMarkdown>
                </div>
              ) : message.isStreaming ? null : (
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
        {!message.isStreaming && message.usage != null && (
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

        {/* Sources shown below the answer card — only after streaming completes */}
        {!message.isStreaming && (message.sources?.length ?? 0) > 0 && (
          <SourcePanel sources={message.sources!} allSources={message.allSources ?? []} />
        )}
      </div>
    </div>
  )
}
