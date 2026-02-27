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
import { useMemo, useState, useEffect } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Message, ToolStep } from '@/hooks/useConversation'
import type { SourceChunk } from '@/types/api'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { SourcePanel } from '@/components/sources/SourcePanel'
// Group 1 — shown while the agent is using tools (analytical phase)
const TOOL_WORDS = [
  'Aligning', 'Analyzing', 'Assessing', 'Balancing', 'Clarifying',
  'Considering', 'Coordinating', 'Evaluating', 'Exploring', 'Forecasting',
  'Integrating', 'Interpreting', 'Measuring', 'Monitoring', 'Navigating',
  'Optimizing', 'Planning', 'Preparing', 'Prioritizing', 'Reconciling',
  'Refining', 'Reviewing', 'Synthesizing', 'Tracking', 'Validating',
  'Verifying',
]

// Group 2 — shown while the agent is streaming its answer
const STREAM_WORDS = [
  'Advocating', 'Assisting', 'Building', 'Collaborating', 'Complying',
  'Consulting', 'Educating', 'Empowering', 'Explaining', 'Facilitating',
  'Finalizing', 'Implementing', 'Informing', 'Maintaining', 'Partnering',
  'Preserving', 'Protecting', 'Publishing', 'Responding', 'Restoring',
  'Safeguarding', 'Stewarding', 'Strengthening', 'Supporting', 'Translating',
  'Updating', 'Upholding',
]

function pickWord(from: string[], exclude?: string): string {
  const pool = exclude ? from.filter((w) => w !== exclude) : from
  return pool[Math.floor(Math.random() * pool.length)]
}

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

/** Collapsible "Thinking" section showing the agent's tool-calling trace. */
function ThinkingSection({ steps, isStreaming, isSynthesizing }: { steps: ToolStep[]; isStreaming: boolean; isSynthesizing: boolean }) {
  // Expanded while streaming (live progress), collapsed by default once done.
  const [open, setOpen] = useState(isStreaming)

  // Sync open state when streaming ends
  useMemo(() => {
    if (!isStreaming) setOpen(false)
  }, [isStreaming]) // eslint-disable-line react-hooks/exhaustive-deps

  // Cycling word — picks from TOOL_WORDS during tool-calling, STREAM_WORDS while synthesizing
  const wordSet = isSynthesizing ? STREAM_WORDS : TOOL_WORDS
  const [word, setWord] = useState(() => pickWord(wordSet))
  const [fading, setFading] = useState(false)

  // Swap word set and restart cycle whenever the phase changes or streaming starts
  useEffect(() => {
    if (!isStreaming) return
    setFading(true)
    const initialSwap = setTimeout(() => {
      setWord(pickWord(isSynthesizing ? STREAM_WORDS : TOOL_WORDS))
      setFading(false)
    }, 250)
    const id = setInterval(() => {
      setFading(true)
      const swapId = setTimeout(() => {
        setWord((prev: string) => pickWord(isSynthesizing ? STREAM_WORDS : TOOL_WORDS, prev))
        setFading(false)
      }, 250)
      return () => clearTimeout(swapId)
    }, 15000)
    return () => {
      clearInterval(id)
      clearTimeout(initialSwap)
    }
  }, [isStreaming, isSynthesizing])

  if (steps.length === 0) return null

  return (
    <div className="mb-2 rounded-lg border border-slate-200 bg-slate-50 text-xs">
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
        {isStreaming && (
          <span className="animate-bounce">🐿️</span>
        )}
        <span className={`font-medium transition-opacity duration-250 ${fading ? 'opacity-0' : 'opacity-100'}`}>
          {isStreaming ? word : 'Done'}
        </span>
        {isStreaming && (
          <span className="font-medium">
            <span className="animate-pulse [animation-delay:0ms]">.</span>
            <span className="animate-pulse [animation-delay:300ms]">.</span>
            <span className="animate-pulse [animation-delay:600ms]">.</span>
          </span>
        )}
        <span className="text-slate-400">({steps.length} step{steps.length !== 1 ? 's' : ''})</span>
      </button>
      {open && (
        <div className="border-t border-slate-200 px-3 py-2 space-y-1.5">
          {steps.map((step, i) => (
            <div key={i} className="flex items-start gap-2">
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
          ))}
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
  // Match canonical [Excerpt N] and deviant forms the LLM occasionally produces:
  //   [Excerpts N, M, P]   — plural with multiple comma-separated numbers
  //   [Excerpt N, Pages X-Y] — single with trailing page info
  //   [Excerpt N, O]       — comma-separated numbers without "Excerpts" plural
  // Strategy: capture the leading digit/comma/space run after "Excerpt(s) ",
  // then skip anything else before the closing ]. Extract all numbers and
  // render one clickable badge per excerpt.
  return answer.replace(/\[Excerpts?\s+([\d,\s]+)[^\]]*\]/gi, (_match, numsStr: string) => {
    const nums = numsStr.match(/\d+/g) ?? []
    if (nums.length === 0) return _match
    return nums.map((n) => buildExcerptLink(n, allSources)).join(' ')
  })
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
          <div className="rounded-2xl bg-blue-600 px-4 py-2.5 text-sm text-white">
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
            isSynthesizing={message.isSynthesizing ?? false}
          />
        )}

        <div className="rounded-2xl bg-white px-4 py-3 shadow-sm ring-1 ring-slate-200">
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
                  <span className="h-2 w-2 rounded-full bg-slate-300 animate-bounce [animation-delay:0ms]" />
                  <span className="h-2 w-2 rounded-full bg-slate-300 animate-bounce [animation-delay:150ms]" />
                  <span className="h-2 w-2 rounded-full bg-slate-300 animate-bounce [animation-delay:300ms]" />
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
            {message.usage.cache_read_tokens > 0 && (
              <> · {message.usage.cache_read_tokens.toLocaleString()} cached</>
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
