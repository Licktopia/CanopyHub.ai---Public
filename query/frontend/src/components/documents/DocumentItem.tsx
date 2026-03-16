/**
 * A single document entry in the sidebar library.
 * Shows filename, page/chunk counts, and a document type badge.
 *
 * Two interaction modes:
 *   - onSelect only:  clicking the row scopes the query to this document (single-doc mode).
 *   - onCheck:        clicking the row or checkbox toggles multi-doc selection.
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
  isChecked?: boolean
  onSelect?: () => void
  /** When provided, a checkbox is shown. Always pass onSelect too — both row and checkbox call onSelect. */
  onCheck?: (checked: boolean) => void
  /** When provided, a TOC icon button is shown on hover. */
  onShowToc?: () => void
  /** Opens the document in the PDF viewer. Only wired for PDFs. */
  onView?: () => void
  /** Downloads the document file. */
  onDownload?: () => void
}

export function DocumentItem({ doc, isSelected, isChecked, onSelect, onCheck, onShowToc, onView, onDownload }: DocumentItemProps) {
  const label = DOC_TYPE_LABELS[doc.document_type] ?? ''
  const hasCheckbox = onCheck !== undefined

  function handleRowClick() {
    if (onSelect) {
      onSelect()
    } else if (onCheck) {
      onCheck(!isChecked)
    }
  }

  return (
    <div
      onClick={handleRowClick}
      className={`group flex items-start gap-2 rounded-lg px-2 py-2 cursor-pointer ${
        isSelected
          ? 'bg-blue-50 ring-1 ring-inset ring-blue-200'
          : isChecked
          ? 'bg-green-50 ring-1 ring-inset ring-green-200'
          : 'hover:bg-slate-100'
      }`}
    >
      {/* Checkbox (multi-doc mode) or document icon (single-doc mode) */}
      {hasCheckbox ? (
        <input
          type="checkbox"
          checked={isChecked ?? false}
          onChange={(e) => onCheck(e.target.checked)}
          onClick={(e) => e.stopPropagation()}
          className="mt-1 h-3.5 w-3.5 shrink-0 accent-green-600 cursor-pointer"
        />
      ) : (
        <svg
          className={`mt-0.5 h-4 w-4 shrink-0 ${isSelected ? 'text-blue-500' : 'text-slate-400'}`}
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
        </svg>
      )}

      <div className="min-w-0 flex-1">
        <p className={`flex items-baseline min-w-0 text-xs font-medium italic ${
          isSelected ? 'text-blue-700' : isChecked ? 'text-green-700' : 'text-slate-700'
        }`} title={doc.role || doc.document_name || doc.filename}>
          <span className="truncate">{doc.role || doc.document_name || doc.filename}</span>
          <span className={`ml-1 shrink-0 not-italic font-normal text-[10px] ${
            isSelected ? 'text-blue-500' : isChecked ? 'text-green-600' : 'text-slate-400'
          }`}>
            ({doc.page_count}p{label ? ` · ${label}` : ''})
          </span>
        </p>
        {(doc.role || doc.document_name) && (
          <p className="truncate text-[10px] text-slate-300" title={doc.filename}>
            {doc.filename}
          </p>
        )}
      </div>

      {/* Action buttons — appear on hover */}
      <div className="ml-1 flex shrink-0 items-center gap-0.5">
        {onView && !doc.filename.endsWith('.xlsx') && (
          <button
            onClick={(e) => { e.stopPropagation(); onView() }}
            className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-600"
            title="View document"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
            </svg>
          </button>
        )}
        {onDownload && (
          <button
            onClick={(e) => { e.stopPropagation(); onDownload() }}
            className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-600"
            title="Download file"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
            </svg>
          </button>
        )}
        {onShowToc && (
          <button
            onClick={(e) => { e.stopPropagation(); onShowToc() }}
            className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-slate-600"
            title="View table of contents"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M4 10h16M4 14h10" />
            </svg>
          </button>
        )}
      </div>
    </div>
  )
}
