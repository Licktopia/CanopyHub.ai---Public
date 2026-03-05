/**
 * A single document entry in the sidebar library.
 * Shows filename, page/chunk counts, and a document type badge.
 *
 * Clicking the item calls onSelect to scope the query to this document.
 * isSelected highlights the active scope.
 *
 * Read-only in the query app — no delete or management buttons.
 * Document management lives in the ingestion app (frontend-ingestion/).
 */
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
}

export function DocumentItem({ doc, isSelected, onSelect }: DocumentItemProps) {
  const label = DOC_TYPE_LABELS[doc.document_type] ?? ''

  return (
    <div
      onClick={onSelect}
      className={`flex items-start gap-2 rounded-lg px-2 py-2 ${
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
        <p className={`truncate text-sm font-medium italic ${isSelected ? 'text-blue-700' : 'text-slate-700'}`} title={doc.role || doc.document_name || doc.filename}>
          {doc.role || doc.document_name || doc.filename}
          <span className={`ml-1 not-italic font-normal ${isSelected ? 'text-blue-500' : 'text-slate-400'}`}>
            ({doc.page_count}p{label ? ` · ${label}` : ''})
          </span>
        </p>
        {(doc.role || doc.document_name) && (
          <p className="truncate text-[10px] text-slate-300" title={doc.filename}>
            {doc.filename}
          </p>
        )}
      </div>
    </div>
  )
}
