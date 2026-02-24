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
function preprocessAnswer(answer: string, allSources: SourceChunk[]): string {
  return answer.replace(/\[Excerpt\s+(\d+)\]/gi, (_match, numStr: string) => {
    const idx = parseInt(numStr, 10) - 1
    if (idx < 0 || idx >= allSources.length) return `[Excerpt ${numStr}]`

    const source = allSources[idx]

    const pagePart = source.page_numbers?.length
      ? `p. ${source.page_numbers[0]}`
      : ''

    const sectionPart = source.section_title ?? ''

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
        return (
          <button
            type="button"
            onClick={() => openViewer(source)}
            className="inline-flex items-center px-1.5 py-0.5 text-xs font-medium bg-blue-50 text-blue-700 border border-blue-200 rounded hover:bg-blue-100 active:bg-blue-200 cursor-pointer whitespace-nowrap align-middle mx-0.5 transition-colors"
            title={`Open in PDF viewer — ${source.document_name}`}
          >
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

        {/* Sources shown below the answer card */}
        {(message.sources?.length ?? 0) > 0 && (
          <SourcePanel sources={message.sources!} />
        )}
      </div>
    </div>
  )
}
