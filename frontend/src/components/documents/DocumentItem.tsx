/**
 * A single document entry in the sidebar library.
 * Shows filename, page/chunk counts, and a delete button.
 */
import { useState } from 'react'
import type { DocumentRecord } from '@/types/api'

const DOC_TYPE_LABELS: Record<string, string> = {
  regional_haze_sip: 'SIP',
  epa_proposal: 'Proposal',
  epa_final_rule: 'Final Rule',
  rtc: 'RTC',
  unknown: '',
}

interface DocumentItemProps {
  doc: DocumentRecord
  onDelete: (id: string) => void
}

export function DocumentItem({ doc, onDelete }: DocumentItemProps) {
  const [confirming, setConfirming] = useState(false)
  const label = DOC_TYPE_LABELS[doc.document_type] ?? ''

  return (
    <div className="group flex items-start gap-2 rounded-lg px-2 py-2 hover:bg-slate-100">
      {/* Document icon */}
      <svg className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
      </svg>

      <div className="min-w-0 flex-1">
        <p className="truncate text-xs font-medium text-slate-700" title={doc.filename}>
          {doc.filename}
        </p>
        <p className="text-xs text-slate-400">
          {doc.page_count}p · {doc.chunk_count} chunks{label ? ` · ${label}` : ''}
        </p>
      </div>

      {/* Delete button — only visible on hover or when confirming */}
      {!confirming ? (
        <button
          onClick={() => setConfirming(true)}
          className="shrink-0 rounded p-0.5 text-slate-300 opacity-0 transition-opacity hover:text-red-400 group-hover:opacity-100"
          title="Delete document"
        >
          <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      ) : (
        <div className="flex shrink-0 items-center gap-1">
          <button
            onClick={() => onDelete(doc.document_id)}
            className="rounded px-1.5 py-0.5 text-xs font-medium text-red-600 hover:bg-red-50"
          >
            Delete
          </button>
          <button
            onClick={() => setConfirming(false)}
            className="rounded px-1.5 py-0.5 text-xs text-slate-400 hover:bg-slate-100"
          >
            Cancel
          </button>
        </div>
      )}
    </div>
  )
}
