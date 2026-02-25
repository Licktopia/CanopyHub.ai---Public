/**
 * A single document entry in the sidebar library.
 * Shows filename, page/chunk counts, and action buttons.
 *
 * Clicking the item (outside of action buttons) calls onSelect to scope
 * the query to this document. isSelected highlights the active scope.
 *
 * When showBundleActions is true (document is in a bundle), also shows an
 * "Ungroup" button so the lawyer can remove the doc from the bundle.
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
  isSelected?: boolean
  onSelect?: () => void
  onDelete: (id: string) => void
  onRemoveFromBundle?: (id: string) => void
  showBundleActions?: boolean
}

export function DocumentItem({
  doc,
  isSelected,
  onSelect,
  onDelete,
  onRemoveFromBundle,
  showBundleActions,
}: DocumentItemProps) {
  const [confirming, setConfirming] = useState(false)
  const label = DOC_TYPE_LABELS[doc.document_type] ?? ''

  return (
    <div
      onClick={onSelect}
      className={`group flex items-start gap-2 rounded-lg px-2 py-2 ${
        isSelected
          ? 'bg-blue-50 ring-1 ring-inset ring-blue-200'
          : 'cursor-pointer hover:bg-slate-100'
      }`}
    >
      {/* Document icon */}
      <svg
        className={`mt-0.5 h-4 w-4 shrink-0 ${isSelected ? 'text-blue-500' : 'text-slate-400'}`}
        fill="none"
        viewBox="0 0 24 24"
        stroke="currentColor"
      >
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
      </svg>

      <div className="min-w-0 flex-1">
        <p className={`truncate text-xs font-medium ${isSelected ? 'text-blue-700' : 'text-slate-700'}`} title={doc.filename}>
          {doc.filename}
        </p>
        <p className="text-xs text-slate-400">
          {doc.page_count}p · {doc.chunk_count} chunks{label ? ` · ${label}` : ''}
        </p>
      </div>

      {/* Action buttons — stop propagation so clicks don't trigger onSelect */}
      <div onClick={(e) => e.stopPropagation()}>
        {!confirming ? (
          <div className="flex shrink-0 items-center gap-0.5 opacity-0 group-hover:opacity-100">
            {/* Ungroup button (only shown for bundle members) */}
            {showBundleActions && onRemoveFromBundle && (
              <button
                onClick={() => onRemoveFromBundle(doc.document_id)}
                className="rounded p-0.5 text-slate-300 transition-colors hover:text-amber-500"
                title="Remove from bundle"
              >
                <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                </svg>
              </button>
            )}
            {/* Delete button */}
            <button
              onClick={() => setConfirming(true)}
              className="rounded p-0.5 text-slate-300 transition-colors hover:text-red-400"
              title="Delete document"
            >
              <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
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
    </div>
  )
}
