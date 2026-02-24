/**
 * A single source chunk card shown below each assistant answer.
 *
 * Displays: document name, page number(s), section title, chunk type badge,
 * and the quoted source text (truncated with "Show more" toggle).
 */
import { useState } from 'react'
import type { SourceChunk } from '@/types/api'
import { usePdfViewer } from '@/context/PdfViewerContext'

const PREVIEW_LENGTH = 280

interface SourceCardProps {
  source: SourceChunk
  index: number
}

export function SourceCard({ source, index }: SourceCardProps) {
  const [expanded, setExpanded] = useState(false)
  const { openViewer } = usePdfViewer()
  const isLong = source.text.length > PREVIEW_LENGTH
  const displayText = expanded || !isLong ? source.text : source.text.slice(0, PREVIEW_LENGTH) + '…'

  // Prefer doc_page_numbers (printed page) over PDF page numbers
  const pageLabel = source.doc_page_numbers
    ? `p. ${source.doc_page_numbers.join('–')}`
    : `PDF p. ${source.page_numbers.join('–')}`

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3 text-sm shadow-sm">
      {/* Header */}
      <div className="mb-2 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <span className="mr-1.5 text-xs font-semibold text-slate-400">#{index + 1}</span>
          <span className="font-medium text-slate-700">{source.document_name}</span>
          <span className="ml-2 text-xs text-slate-500">{pageLabel}</span>
          {source.section_title && (
            <span className="ml-2 text-xs text-slate-400">§ {source.section_title}</span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {source.chunk_type === 'table' && (
            <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-700">
              TABLE
            </span>
          )}
          <button
            onClick={() => openViewer(source)}
            title="Open citation in PDF viewer"
            className="rounded px-1.5 py-0.5 text-xs font-medium text-blue-600 hover:bg-blue-50"
          >
            View
          </button>
        </div>
      </div>

      {/* Quoted text */}
      <blockquote className="border-l-2 border-slate-200 pl-3 text-xs leading-relaxed text-slate-600 italic">
        {displayText}
      </blockquote>

      {isLong && (
        <button
          onClick={() => setExpanded(!expanded)}
          className="mt-1 text-xs text-blue-600 hover:underline"
        >
          {expanded ? 'Show less' : 'Show more'}
        </button>
      )}
    </div>
  )
}
