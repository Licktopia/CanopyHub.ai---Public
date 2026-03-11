/**
 * Autocomplete popover that appears when the user types '@' in the query textarea.
 *
 * Shows documents in the current scope, filtered by the text typed after '@'.
 * Arrow keys navigate, Enter or click selects, Esc closes.
 *
 * Rendered via a React portal into document.body with position:fixed anchored
 * to the exact pixel position of the '@' character — never clipped by any
 * overflow:hidden ancestor (e.g. react-resizable-panels).
 */
import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import type { DocumentRecord } from '@/types/api'

interface DocumentMentionPopoverProps {
  documents: DocumentRecord[]
  filter: string
  selectedIndex: number
  onSelect: (doc: DocumentRecord) => void
  onClose: () => void
  /** Viewport-space pixel position of the '@' character (top-left of caret line). */
  anchorPos: { x: number; y: number }
}

export function DocumentMentionPopover({
  documents,
  filter,
  selectedIndex,
  onSelect,
  onClose: _onClose,
  anchorPos,
}: DocumentMentionPopoverProps) {
  const listRef = useRef<HTMLDivElement>(null)

  const ROLE_ORDER: Record<string, number> = { master: 0, appendix: 1, supporting: 2 }

  const filtered = documents
    .filter((doc) => {
      const label = (doc.role || doc.document_name || doc.filename).toLowerCase()
      const filename = doc.filename.toLowerCase()
      const q = filter.toLowerCase()
      return label.includes(q) || filename.includes(q)
    })
    .sort((a, b) => {
      const ro = (ROLE_ORDER[a.bundle_role ?? ''] ?? 3) - (ROLE_ORDER[b.bundle_role ?? ''] ?? 3)
      if (ro !== 0) return ro
      return (a.role || a.document_name || a.filename).localeCompare(b.role || b.document_name || b.filename)
    })

  // Scroll selected item into view
  useEffect(() => {
    const el = listRef.current?.querySelector(`[data-idx="${selectedIndex}"]`) as HTMLElement | null
    el?.scrollIntoView({ block: 'nearest' })
  }, [selectedIndex])

  if (filtered.length === 0) return null

  // Clamp left so the popover doesn't overflow the right edge of the viewport.
  const popoverWidth = 280
  const left = Math.min(anchorPos.x, window.innerWidth - popoverWidth - 8)

  return createPortal(
    <div
      style={{
        position: 'fixed',
        left,
        // Sit just above the caret line; anchorPos.y is the top of the '@' line.
        bottom: window.innerHeight - anchorPos.y + 4,
        width: popoverWidth,
        zIndex: 9999,
      }}
      className="max-h-48 overflow-y-auto rounded-lg border border-slate-200 bg-white shadow-lg"
      ref={listRef}
    >
      <div className="px-2 py-1 border-b border-slate-100">
        <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
          Mention a document
        </span>
      </div>
      {filtered.map((doc, idx) => {
        const label = doc.role || doc.document_name || doc.filename
        const isActive = idx === selectedIndex
        return (
          <div
            key={doc.document_id}
            data-idx={idx}
            onClick={() => onSelect(doc)}
            className={`flex items-center gap-2 px-3 py-1.5 cursor-pointer text-sm ${
              isActive ? 'bg-blue-50 text-blue-700' : 'hover:bg-slate-50 text-slate-700'
            }`}
          >
            <svg className="h-3.5 w-3.5 shrink-0 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
            </svg>
            <span className="truncate flex-1">{label}</span>
            {doc.bundle_role && (
              <span className="shrink-0 text-[9px] font-bold text-slate-400 uppercase">{doc.bundle_role}</span>
            )}
          </div>
        )
      })}
    </div>,
    document.body,
  )
}
