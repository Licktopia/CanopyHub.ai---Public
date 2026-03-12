/**
 * Modal displaying the table of contents for a document.
 *
 * Shows a table of sections with doc page range and PDF page range.
 * Dismissed via the ✕ button, Escape key, or clicking the backdrop.
 */
import { useEffect } from 'react'
import type { DocumentSection } from '@/types/api'

interface TocModalProps {
  documentName: string
  sections: DocumentSection[]
  loading: boolean
  onClose: () => void
  /** Whether the document has a formal TOC. null/undefined = unknown (treated as no TOC). */
  hasToc?: boolean | null
  /** Whether the document is an Excel file — hides PDF Pages column, labels doc pages as Sheet. */
  isExcel?: boolean
}

export function TocModal({ documentName, sections, loading, onClose, hasToc, isExcel }: TocModalProps) {
  const label = hasToc === true ? 'Table of Contents' : 'Detected Sections'
  const subtitle = hasToc !== true
    ? 'No formal table of contents — sections inferred from document formatting'
    : null
  // Dismiss on Escape
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [onClose])

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      onClick={onClose}
    >
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/30 backdrop-blur-sm" />

      {/* Modal */}
      <div
        className="relative z-10 flex max-h-[80vh] w-full max-w-2xl flex-col rounded-xl border border-slate-200 bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between border-b border-slate-200 px-5 py-4">
          <div className="min-w-0 flex-1 pr-4">
            <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              {label}
            </p>
            <p className="mt-0.5 truncate text-sm font-semibold text-slate-700" title={documentName}>
              {documentName}
            </p>
            {subtitle && (
              <p className="mt-1.5 inline-flex items-center gap-1 rounded-md bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-700 ring-1 ring-inset ring-amber-200">
                ⚠ {subtitle}
              </p>
            )}
          </div>
          <button
            onClick={onClose}
            className="shrink-0 rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600 transition-colors"
            title="Close"
          >
            <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Body */}
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-3">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-sm text-slate-400">
              <div className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
              Loading…
            </div>
          ) : sections.length > 0 ? (
            <table className="w-full text-xs text-slate-600">
              <thead>
                <tr className="border-b border-slate-200 text-[10px] uppercase tracking-wider text-slate-400">
                  <th className="pb-2 pr-4 text-left font-semibold">Section</th>
                  <th className="pb-2 pr-4 text-right font-semibold whitespace-nowrap">
                    {isExcel ? 'Sheet' : 'Doc Pages'}
                  </th>
                  {!isExcel && (
                    <th className="pb-2 text-right font-semibold whitespace-nowrap">PDF Pages</th>
                  )}
                </tr>
              </thead>
              <tbody>
                {sections.map((sec, i) => {
                  const docRange = sec.start_doc_page
                    ? sec.start_doc_page === sec.end_doc_page
                      ? sec.start_doc_page
                      : `${sec.start_doc_page}–${sec.end_doc_page}`
                    : '—'
                  const pdfRange = sec.start_page === sec.end_page
                    ? String(sec.start_page)
                    : `${sec.start_page}–${sec.end_page}`
                  return (
                    <tr key={i} className="border-b border-slate-100 last:border-0 hover:bg-slate-50">
                      <td
                        className="py-1.5 pr-4 text-left"
                        style={{ paddingLeft: sec.level && sec.level > 1 ? `${(sec.level - 1) * 1}rem` : undefined }}
                      >
                        {sec.section_title}
                      </td>
                      <td className="py-1.5 pr-4 text-right tabular-nums text-slate-400 whitespace-nowrap">{docRange}</td>
                      {!isExcel && (
                        <td className="py-1.5 text-right tabular-nums text-slate-400 whitespace-nowrap">{pdfRange}</td>
                      )}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          ) : (
            <p className="py-8 text-center text-sm italic text-slate-400">No sections detected.</p>
          )}
        </div>
      </div>
    </div>
  )
}
