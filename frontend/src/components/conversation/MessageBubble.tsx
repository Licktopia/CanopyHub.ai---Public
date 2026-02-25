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
import { useMemo } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Message } from '@/hooks/useConversation'
import type { SourceChunk } from '@/types/api'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { SourcePanel } from '@/components/sources/SourcePanel'
import { StreamingIndicator } from './StreamingIndicator'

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

function preprocessAnswer(answer: string, allSources: SourceChunk[]): string {
  // Match [Excerpt N] strictly, but also tolerate [Excerpt N, Pages X-Y] or other
  // variations the LLM occasionally produces — always extract just the number.
  return answer.replace(/\[Excerpt\s+(\d+)[^\]]*\]/gi, (_match, numStr: string) => {
    const idx = parseInt(numStr, 10) - 1
    if (idx < 0 || idx >= allSources.length) return `[Excerpt ${numStr}]`

    const source = allSources[idx]

    const pagePart = source.page_numbers?.length
      ? `p. ${source.page_numbers[0]}`
      : ''

    // For non-text chunks (figures, tables) the section_title is often the
    // full caption, which can be very long. Use a short type label instead.
    const typeLabel = CHUNK_TYPE_LABEL[source.chunk_type]
    const sectionPart = typeLabel ?? truncate(source.section_title ?? '', 35)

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
                <StreamingIndicator />
              )}
            </>
          )}
        </div>

        {/* Sources shown below the answer card — only after streaming completes */}
        {!message.isStreaming && (message.sources?.length ?? 0) > 0 && (
          <SourcePanel sources={message.sources!} allSources={message.allSources ?? []} />
        )}
      </div>
    </div>
  )
}
