/**
 * Scrollable list of ingested documents in the sidebar.
 *
 * Scope selection:
 *   - Click bundle title or bundle checkbox → toggle bundle scope on/off.
 *   - Click a document row or its checkbox → toggle single-doc scope on/off.
 *   - Click a standalone (ungrouped) document → single-doc scope (no checkboxes).
 *
 * Selecting a doc while a bundle is active switches to single-doc scope.
 * Selecting a bundle while a doc is active switches to bundle scope.
 * Clicking the active item again clears the scope.
 *
 * Drag-and-drop reordering:
 *   - Drag bundles up/down via the grip handle on the bundle header.
 *   - Drag documents up/down within their bundle via the grip handle on each row.
 *   - Documents cannot be dragged outside their bundle.
 *   - Order is local UI state only (not persisted to the backend).
 *
 * No delete or management buttons — those live in the ingestion app.
 */
import { useState, useEffect, useRef, useMemo } from 'react'
import type { BundleRecord, DocumentRecord, DocumentSection, QueryScope } from '@/types/api'
import { getDocumentSections } from '@/api/documents'
import client from '@/api/client'
import { DocumentItem } from './DocumentItem'
import { TocModal } from './TocModal'
import { useTutorial } from '@/context/TutorialContext'
import { usePdfViewer } from '@/context/PdfViewerContext'

const PROGRAM_LABELS: Record<string, string> = {
  regional_haze: 'Regional Haze',
  naaqs:         'NAAQS',
}
const PROGRAM_COLORS: Record<string, string> = {
  regional_haze: 'bg-blue-100 text-blue-700',
  naaqs:         'bg-emerald-100 text-emerald-700',
}

/** Download a document file via the authenticated API client and trigger a save dialog. */
async function downloadFile(documentId: string, filename: string) {
  const res = await client.get(`/documents/${documentId}/file`, { responseType: 'blob' })
  const url = URL.createObjectURL(res.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

/** Open an Excel file in the user's default app by opening the blob URL in a new tab. */
async function openExcelFile(documentId: string) {
  const res = await client.get(`/documents/${documentId}/file`, { responseType: 'blob' })
  const blob = new Blob([res.data as BlobPart], {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  })
  const url = URL.createObjectURL(blob)
  window.open(url, '_blank')
  setTimeout(() => URL.revokeObjectURL(url), 30_000)
}

// ── WorkingGroupPicker ─────────────────────────────────────────────────────────
// Combobox: type to filter groups, click to select, clear to reset.

function WorkingGroupPicker({
  bundles,
  activeBundleId,
  onChange,
}: {
  bundles: BundleRecord[]
  activeBundleId: string | null
  onChange: (bundleId: string | null) => void
}) {
  const activeBundle = bundles.find((b) => b.bundle_id === activeBundleId) ?? null
  const [inputValue, setInputValue] = useState(activeBundle?.title ?? '')
  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)

  // Keep input text in sync when active bundle changes from outside (e.g. deleted).
  useEffect(() => {
    setInputValue(activeBundle?.title ?? '')
  }, [activeBundleId, activeBundle?.title])

  // Close dropdown on outside click.
  useEffect(() => {
    function handleMouseDown(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
        // If input doesn't match a selected group, revert to active bundle name.
        setInputValue(activeBundle?.title ?? '')
      }
    }
    document.addEventListener('mousedown', handleMouseDown)
    return () => document.removeEventListener('mousedown', handleMouseDown)
  }, [activeBundle?.title])

  const filtered = useMemo(() => {
    const q = inputValue.toLowerCase()
    const list = q ? bundles.filter((b) => b.title.toLowerCase().includes(q)) : bundles
    return [...list].sort((a, b) => a.title.localeCompare(b.title))
  }, [bundles, inputValue])

  function handleSelect(bundle: BundleRecord) {
    onChange(bundle.bundle_id)
    setInputValue(bundle.title)
    setOpen(false)
  }

  function handleClear() {
    onChange(null)
    setInputValue('')
    setOpen(false)
  }

  return (
    <div className="border-b border-slate-200/70 px-3 py-2.5" ref={containerRef}>
      <label className="mb-1.5 block text-[10px] font-semibold uppercase tracking-wider text-slate-400">
        Working Group
      </label>
      <div className="relative">
        {/* Search icon */}
        <svg
          className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400"
          fill="none" viewBox="0 0 24 24" stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
        </svg>

        {/* Selected display — shown when a bundle is chosen and the dropdown is closed */}
        {activeBundle && !open ? (
          <button
            onClick={() => { setInputValue(''); setOpen(true) }}
            className="flex w-full items-center gap-1.5 rounded-md border border-slate-200 bg-white py-1.5 pl-7 pr-6 text-left"
          >
            <span className="min-w-0 flex-1 truncate text-xs font-medium text-slate-700">
              {activeBundle.title}
            </span>
            {activeBundle.program && PROGRAM_LABELS[activeBundle.program] && (
              <span className={`shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold tracking-wide ${PROGRAM_COLORS[activeBundle.program] ?? 'bg-slate-100 text-slate-500'}`}>
                {PROGRAM_LABELS[activeBundle.program]}
              </span>
            )}
          </button>
        ) : (
          <input
            type="text"
            value={inputValue}
            onChange={(e) => { setInputValue(e.target.value); setOpen(true) }}
            onFocus={() => setOpen(true)}
            onClick={() => setOpen(true)}
            placeholder="Search groups…"
            className="w-full rounded-md border border-slate-200 bg-white py-1.5 pl-7 pr-6 text-xs font-medium text-slate-700 placeholder-slate-400 focus:border-[#6B7A2A] focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]"
            // eslint-disable-next-line jsx-a11y/no-autofocus
            autoFocus
          />
        )}

        {/* Clear button */}
        {(activeBundle || inputValue) && (
          <button
            onMouseDown={(e) => { e.preventDefault(); handleClear() }}
            className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        )}
        {/* Dropdown */}
        {open && filtered.length > 0 && (
          <ul className="absolute left-0 right-0 top-full z-50 mt-1 max-h-48 overflow-y-auto rounded-md border border-slate-200 bg-white py-1 shadow-lg">
            {filtered.map((b) => (
              <li key={b.bundle_id}>
                <button
                  onMouseDown={(e) => { e.preventDefault(); handleSelect(b) }}
                  className={`flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left text-xs font-medium hover:bg-[#f0f4e8] ${
                    b.bundle_id === activeBundleId ? 'bg-[#f0f4e8] text-[#6B7A2A]' : 'text-slate-700'
                  }`}
                >
                  <span className="min-w-0 flex-1 truncate">{b.title}</span>
                  {b.program && PROGRAM_LABELS[b.program] && (
                    <span className={`shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold tracking-wide ${PROGRAM_COLORS[b.program] ?? 'bg-slate-100 text-slate-500'}`}>
                      {PROGRAM_LABELS[b.program]}
                    </span>
                  )}
                </button>
              </li>
            ))}
          </ul>
        )}
        {open && filtered.length === 0 && inputValue && (
          <div className="absolute left-0 right-0 top-full z-50 mt-1 rounded-md border border-slate-200 bg-white px-2.5 py-2 text-xs text-slate-400 shadow-lg">
            No groups match
          </div>
        )}
      </div>
    </div>
  )
}

// MIME-type keys used in dataTransfer to distinguish bundle drags from doc drags.
// Using vendor-prefixed strings avoids collisions with browser built-ins.
const DRAG_TYPE_BUNDLE = 'application/x-sip-bundle'
const DRAG_TYPE_DOC = 'application/x-sip-doc'

const BUNDLE_ROLE_BADGES: Record<string, string> = {
  master:     'MASTER',
  appendix:   'APPENDIX',
  supporting: 'SUPPORTING',
}

const BUNDLE_ROLE_COLORS: Record<string, string> = {
  master:     'bg-amber-100 text-amber-700',
  appendix:   'bg-teal-100 text-teal-700',
  supporting: 'bg-purple-100 text-purple-700',
}

// Six-dot grip icon — standard drag handle affordance.
function GripIcon() {
  return (
    <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" fill="currentColor" aria-hidden>
      <circle cx="5" cy="4" r="1.2" /><circle cx="11" cy="4" r="1.2" />
      <circle cx="5" cy="8" r="1.2" /><circle cx="11" cy="8" r="1.2" />
      <circle cx="5" cy="12" r="1.2" /><circle cx="11" cy="12" r="1.2" />
    </svg>
  )
}

// ── BundleSection ─────────────────────────────────────────────────────────────

interface BundleSectionProps {
  bundle: BundleRecord
  documents: DocumentRecord[]
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  // Bundle-level drag handlers (implemented in DocumentLibrary)
  onBundleDragStart: (bundleId: string, e: React.DragEvent) => void
  onBundleDragOver: (bundleId: string, e: React.DragEvent) => void
  onBundleDragEnd: () => void
  isDragOver: boolean
}

function BundleSection({
  bundle,
  documents,
  scope,
  onScopeChange,
  onBundleDragStart,
  onBundleDragOver,
  onBundleDragEnd,
  isDragOver,
}: BundleSectionProps) {
  const { openViewer } = usePdfViewer()
  const [expanded, setExpanded] = useState(true)
  const [tocDocumentId, setTocDocumentId] = useState<string | null>(null)
  const [tocSections, setTocSections] = useState<DocumentSection[]>([])
  const [tocLoading, setTocLoading] = useState(false)

  async function handleShowToc(doc: DocumentRecord) {
    setTocDocumentId(doc.document_id)
    setTocSections([])
    setTocLoading(true)
    try {
      const sections = await getDocumentSections(doc.document_id)
      setTocSections(sections)
    } catch {
      setTocSections([])
    } finally {
      setTocLoading(false)
    }
  }

  const tocDocument = tocDocumentId
    ? documents.find((d) => d.document_id === tocDocumentId) ?? null
    : null

  // Derive member docs from props sorted: Master → Appendix (A-Z) → Supporting (A-Z).
  const ROLE_ORDER: Record<string, number> = { master: 0, appendix: 1, supporting: 2 }
  const bundleEntryMap = new Map(bundle.documents.map((bd) => [bd.document_id, bd]))
  const memberDocIds = new Set(bundleEntryMap.keys())
  const memberDocsFromProps = documents
    .filter((d) => memberDocIds.has(d.document_id))
    .sort((a, b) => {
      const entryA = bundleEntryMap.get(a.document_id)
      const entryB = bundleEntryMap.get(b.document_id)
      const ro = (ROLE_ORDER[entryA?.bundle_role ?? ''] ?? 2) - (ROLE_ORDER[entryB?.bundle_role ?? ''] ?? 2)
      if (ro !== 0) return ro
      return (entryA?.role || a.document_name || a.filename).localeCompare(entryB?.role || b.document_name || b.filename)
    })

  // Local doc order for drag reordering. Synced when documents prop changes
  // (new doc ingested or removed) without clobbering the user's custom order.
  const [docOrder, setDocOrder] = useState<string[]>(() =>
    memberDocsFromProps.map((d) => d.document_id)
  )
  const dragDocRef = useRef<string | null>(null)
  const [dragOverDocId, setDragOverDocId] = useState<string | null>(null)

  useEffect(() => {
    const incomingIds = bundle.documents.map((bd) => bd.document_id)
    setDocOrder((prev) => {
      const validSet = new Set(incomingIds)
      const existingSet = new Set(prev)
      const newIds = incomingIds.filter((id) => !existingSet.has(id))
      return [...prev.filter((id) => validSet.has(id)), ...newIds]
    })
  }, [documents, bundle.documents])

  const orderedDocs = docOrder
    .map((id) => memberDocsFromProps.find((d) => d.document_id === id))
    .filter(Boolean) as DocumentRecord[]

  const isBundleSelected = scope?.type === 'bundle' && scope.bundle_id === bundle.bundle_id
  const isHawaiiBundle = bundle.title.toLowerCase().includes('hawaii')

  function handleBundleToggle() {
    onScopeChange(isBundleSelected ? null : { type: 'bundle', bundle_id: bundle.bundle_id })
  }

  function handleDocToggle(docId: string) {
    const bid = bundle.bundle_id
    if (scope?.type === 'document' && scope.document_id === docId) {
      onScopeChange(null)
    } else if (scope?.type === 'document') {
      onScopeChange({ type: 'documents', document_ids: [scope.document_id, docId], bundle_id: bid })
    } else if (scope?.type === 'documents') {
      if (scope.document_ids.includes(docId)) {
        const newIds = scope.document_ids.filter((id) => id !== docId)
        if (newIds.length === 0) onScopeChange(null)
        else if (newIds.length === 1) onScopeChange({ type: 'document', document_id: newIds[0], bundle_id: bid })
        else onScopeChange({ type: 'documents', document_ids: newIds, bundle_id: bid })
      } else {
        onScopeChange({ type: 'documents', document_ids: [...scope.document_ids, docId], bundle_id: bid })
      }
    } else {
      onScopeChange({ type: 'document', document_id: docId, bundle_id: bid })
    }
  }

  // ── Document drag handlers ──────────────────────────────────────────────────

  function handleDocDragStart(docId: string, e: React.DragEvent) {
    // Stop propagation so the bundle-level dragstart doesn't also fire.
    e.stopPropagation()
    dragDocRef.current = docId
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData(DRAG_TYPE_DOC, docId)
  }

  function handleDocDragOver(docId: string, e: React.DragEvent) {
    if (!e.dataTransfer.types.includes(DRAG_TYPE_DOC)) return
    e.preventDefault()
    e.stopPropagation() // don't bubble up to bundle drag handler
    e.dataTransfer.dropEffect = 'move'
    if (!dragDocRef.current || dragDocRef.current === docId) return
    setDragOverDocId(docId)
    // Live-swap order as the user drags across rows.
    setDocOrder((prev) => {
      const from = prev.indexOf(dragDocRef.current!)
      const to = prev.indexOf(docId)
      if (from === -1 || to === -1) return prev
      const next = [...prev]
      next.splice(from, 1)
      next.splice(to, 0, dragDocRef.current!)
      return next
    })
  }

  function handleDocDragEnd() {
    dragDocRef.current = null
    setDragOverDocId(null)
  }

  const headerBg = isDragOver
    ? 'bg-blue-50/60 ring-1 ring-inset ring-blue-300'
    : isBundleSelected
    ? 'bg-green-50/60 ring-1 ring-inset ring-green-200'
    : 'hover:bg-slate-100'

  return (
    <div
      className={`mb-1 rounded-md transition-colors ${isDragOver ? 'ring-2 ring-blue-200' : ''}`}
      // Handle bundle-level dragover/drop (for reordering bundles).
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes(DRAG_TYPE_BUNDLE)) {
          onBundleDragOver(bundle.bundle_id, e)
        }
      }}
      onDrop={(e) => {
        if (e.dataTransfer.types.includes(DRAG_TYPE_BUNDLE)) e.preventDefault()
      }}
      data-tutorial-id={isHawaiiBundle ? 'hawaii-bundle-header' : undefined}
    >
      {/* Bundle header row */}
      <div className={`group flex items-center rounded-md ${headerBg}`}>
        {/* Grip handle — only this element is draggable; clicks on the rest of the row still work. */}
        <span
          draggable
          onDragStart={(e) => {
            e.dataTransfer.setData(DRAG_TYPE_BUNDLE, bundle.bundle_id)
            onBundleDragStart(bundle.bundle_id, e)
          }}
          onDragEnd={onBundleDragEnd}
          className="ml-1 shrink-0 cursor-grab px-0.5 py-1.5 text-slate-200 opacity-0 transition-opacity group-hover:opacity-100 hover:text-slate-400 active:cursor-grabbing"
          title="Drag to reorder"
        >
          <GripIcon />
        </span>

        {/* Bundle checkbox — same action as clicking the title */}
        <input
          type="checkbox"
          checked={isBundleSelected}
          onChange={handleBundleToggle}
          onClick={(e) => e.stopPropagation()}
          title="Select this bundle"
          className="ml-0.5 h-3.5 w-3.5 shrink-0 accent-green-600 cursor-pointer"
        />

        {/* Chevron: expand/collapse only */}
        <button
          onClick={() => setExpanded((v) => !v)}
          className="shrink-0 p-1.5 text-slate-400 hover:text-slate-600"
          title={expanded ? 'Collapse' : 'Expand'}
        >
          <svg
            className={`h-3 w-3 transition-transform ${expanded ? 'rotate-90' : ''}`}
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
          </svg>
        </button>

        {/* Bundle title — same action as the checkbox */}
        <button
          onClick={handleBundleToggle}
          className="flex min-w-0 flex-1 items-center gap-1.5 py-1.5 pr-2 text-left"
          title={`Scope to: ${bundle.title}`}
        >
          <svg
            className={`h-4 w-4 shrink-0 ${isBundleSelected ? 'text-green-600' : 'text-slate-400'}`}
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
          </svg>
          <span className="flex min-w-0 flex-1 items-baseline" title={bundle.title}>
            <span className={`truncate text-sm font-semibold ${isBundleSelected ? 'text-green-700' : 'text-slate-700'}`}>
              {bundle.title}
            </span>
            <span className={`ml-1 shrink-0 text-[10px] ${isBundleSelected ? 'text-green-600' : 'text-slate-400'}`}>
              ({orderedDocs.reduce((sum, d) => sum + (d.page_count ?? 0), 0)}p)
            </span>
          </span>
          <span className={`shrink-0 text-sm ${isBundleSelected ? 'text-green-600 font-medium' : 'text-slate-400'}`}>
            ({orderedDocs.length})
          </span>
        </button>
      </div>

      {/* Member documents */}
      {expanded && (
        <div className="ml-4 overflow-hidden space-y-0.5 border-l border-slate-200 pl-2">
          {orderedDocs.length === 0 ? (
            <p className="py-1 text-xs text-slate-400 italic">No documents assigned</p>
          ) : (
            orderedDocs.map((doc) => {
              const entry = bundleEntryMap.get(doc.document_id)
              const roleBadge = entry?.bundle_role ? BUNDLE_ROLE_BADGES[entry.bundle_role] : null
              const roleColor = entry?.bundle_role ? BUNDLE_ROLE_COLORS[entry.bundle_role] : ''
              const isDocSelected =
                isBundleSelected ||
                (scope?.type === 'document' && scope.document_id === doc.document_id) ||
                (scope?.type === 'documents' && scope.document_ids.includes(doc.document_id))
              const isDragOverDoc = dragOverDocId === doc.document_id
              return (
                <div
                  key={doc.document_id}
                  onDragOver={(e) => handleDocDragOver(doc.document_id, e)}
                  onDragEnd={handleDocDragEnd}
                  onDrop={(e) => {
                    if (e.dataTransfer.types.includes(DRAG_TYPE_DOC)) e.preventDefault()
                  }}
                  className={`rounded-lg transition-colors ${isDragOverDoc ? 'ring-1 ring-blue-300' : ''}`}
                >
                  {roleBadge && (
                    <span
                      className={`ml-6 inline-flex items-center gap-1 max-w-[calc(100%-1.5rem)] truncate rounded px-1 py-0.5 text-[9px] font-bold tracking-wide transition-opacity cursor-pointer hover:opacity-70 ${roleColor}`}
                      title={entry?.description || undefined}
                    >
                      {roleBadge}
                      {doc.filename.toLowerCase().endsWith('.xlsx') && (
                        <svg className="h-2.5 w-2.5 shrink-0 text-emerald-500" viewBox="0 0 16 16" fill="currentColor">
                          <path d="M14 4.5V14a2 2 0 01-2 2H4a2 2 0 01-2-2V2a2 2 0 012-2h5.5L14 4.5zm-3 0A1.5 1.5 0 019.5 3V1H4a1 1 0 00-1 1v12a1 1 0 001 1h8a1 1 0 001-1V4.5h-2z"/>
                        </svg>
                      )}
                    </span>
                  )}
                  <div className="group flex items-center gap-0.5">
                    {/* Doc grip handle */}
                    <span
                      draggable
                      onDragStart={(e) => handleDocDragStart(doc.document_id, e)}
                      className="shrink-0 cursor-grab px-0.5 text-slate-200 opacity-0 transition-opacity group-hover:opacity-100 hover:text-slate-400 active:cursor-grabbing"
                      title="Drag to reorder"
                    >
                      <GripIcon />
                    </span>
                    <div className="min-w-0 flex-1">
                      <DocumentItem
                        doc={doc}
                        isChecked={isDocSelected}
                        onSelect={() => handleDocToggle(doc.document_id)}
                        onCheck={(_checked) => handleDocToggle(doc.document_id)}
                        onShowToc={() => void handleShowToc(doc)}
                        onView={() => doc.filename.endsWith('.xlsx')
                          ? void openExcelFile(doc.document_id)
                          : openViewer({
                            document_id: doc.document_id,
                            document_name: entry?.role || doc.document_name || doc.filename,
                            page_numbers: [1],
                            text: '',
                            chunk_type: 'text',
                            quoted_text: null,
                          })
                        }
                        onDownload={() => void downloadFile(doc.document_id, doc.filename)}
                      />
                    </div>
                  </div>
                </div>
              )
            })
          )}
        </div>
      )}

      {tocDocument && (
        <TocModal
          documentName={bundleEntryMap.get(tocDocument.document_id)?.role || tocDocument.document_name || tocDocument.filename}
          sections={tocSections}
          loading={tocLoading}
          onClose={() => setTocDocumentId(null)}
          hasToc={tocDocument.has_toc}
          isExcel={tocDocument.filename.endsWith('.xlsx')}
        />
      )}
    </div>
  )
}

// ── DocumentLibrary ───────────────────────────────────────────────────────────

interface DocumentLibraryProps {
  documents: DocumentRecord[]
  /** Active bundles only — never includes archived bundles (WorkingGroupPicker must not show them). */
  bundles: BundleRecord[]
  isLoading: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onWorkingGroupChange?: (bundleId: string | null) => void
  /** Archived bundle for the active conversation. When set, it is shown as the visible
   *  bundle section (replacing the picker-driven view) so the user can see which documents
   *  were in scope. Never shown in WorkingGroupPicker or selectable as a new group. */
  activeArchivedBundle?: BundleRecord | null
}

export function DocumentLibrary({
  documents,
  bundles,
  isLoading,
  scope,
  onScopeChange,
  onWorkingGroupChange,
  activeArchivedBundle,
}: DocumentLibraryProps) {
  const { step } = useTutorial()
  const isTutorialActive = step !== null
  const { openViewer } = usePdfViewer()

  // Working group: when set, restricts the sidebar to one bundle and auto-scopes to it.
  const [activeBundleId, setActiveBundleId] = useState<string | null>(null)

  function handleWorkingGroupChange(bundleId: string | null) {
    setActiveBundleId(bundleId)
    // Clear scope when switching groups so the user chooses scope explicitly.
    onScopeChange(null)
    onWorkingGroupChange?.(bundleId)
  }

  // When the tutorial ends, keep the Hawaii bundle visible by setting it as the
  // active working group so the user isn't left with an empty sidebar.
  const prevTutorialActiveRef = useRef(isTutorialActive)
  useEffect(() => {
    if (prevTutorialActiveRef.current && !isTutorialActive) {
      const hawaiiBundle = bundles.find((b) => b.title.toLowerCase().includes('hawaii'))
      if (hawaiiBundle) setActiveBundleId(hawaiiBundle.bundle_id)
    }
    prevTutorialActiveRef.current = isTutorialActive
  }, [isTutorialActive, bundles])

  // If the active bundle is removed (deleted or superseded) from the active list, clear it.
  // This only applies to activeBundleId (the working-group-picker-driven bundle) — archived
  // bundles are displayed via activeArchivedBundle directly and never stored in activeBundleId.
  useEffect(() => {
    if (activeBundleId && !bundles.find((b) => b.bundle_id === activeBundleId)) {
      setActiveBundleId(null)
      onScopeChange(null)
    }
  }, [bundles, activeBundleId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Sync the working group picker when scope is set externally (e.g. loading a conversation).
  // Read bundle_id from all typed scope variants — document and documents scopes carry it.
  // IMPORTANT: only set activeBundleId for ACTIVE bundles. Archived bundles are displayed via
  // activeArchivedBundle (set asynchronously after getBundle resolves) — setting activeBundleId
  // for an archived bundle would race with the cleanup above, which would then call
  // onScopeChange(null) before activeArchivedBundle is populated.
  const externalBundleId =
    scope?.type === 'bundle' ? scope.bundle_id
    : scope?.type === 'document' ? scope.bundle_id
    : scope?.type === 'documents' ? scope.bundle_id
    : null
  useEffect(() => {
    if (externalBundleId && externalBundleId !== activeBundleId) {
      const isActive = bundles.some((b) => b.bundle_id === externalBundleId)
      if (isActive) {
        setActiveBundleId(externalBundleId)
        onWorkingGroupChange?.(externalBundleId)
      }
    }
  }, [externalBundleId]) // eslint-disable-line react-hooks/exhaustive-deps

  const dragBundleRef = useRef<string | null>(null)
  const [dragOverBundleId, setDragOverBundleId] = useState<string | null>(null)

  // During the tutorial, only show the Hawaii bundle so it's easy to find.
  // When an archived bundle is active (loaded from a conversation), show it directly —
  //   activeBundleId is never set for archived bundles to avoid the cleanup-race condition.
  // When a working group is active, show that bundle only.
  // When no group is selected (and not in tutorial), show nothing.
  const visibleBundles = isTutorialActive
    ? bundles.filter((b) => b.title.toLowerCase().includes('hawaii'))
    : activeArchivedBundle
    ? [activeArchivedBundle]
    : activeBundleId
    ? bundles.filter((b) => b.bundle_id === activeBundleId)
    : []

  // Ungrouped docs are never shown in the query sidebar (scope is group-first).
  const ungrouped: DocumentRecord[] = []

  // ── Bundle drag handlers ────────────────────────────────────────────────────

  function handleBundleDragStart(bundleId: string, _e: React.DragEvent) {
    dragBundleRef.current = bundleId
  }

  function handleBundleDragOver(bundleId: string, e: React.DragEvent) {
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
    if (!dragBundleRef.current || dragBundleRef.current === bundleId) return
    setDragOverBundleId(bundleId)
  }

  function handleBundleDragEnd() {
    dragBundleRef.current = null
    setDragOverBundleId(null)
  }

  return (
    <div data-tutorial-id="document-sidebar" className="flex-1 overflow-y-auto pr-3">
      {/* Working group picker — visible whenever bundles exist, including during tutorial */}
      {bundles.length > 0 && (
        <div data-tutorial-id="working-group-picker">
          <WorkingGroupPicker
            bundles={bundles}
            activeBundleId={activeBundleId}
            onChange={handleWorkingGroupChange}
          />
        </div>
      )}

      {isLoading && documents.length === 0 && (
        <div className="flex items-center gap-2 px-3 py-3 text-xs text-slate-400">
          <div className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
          Loading…
        </div>
      )}

      {!isLoading && documents.length === 0 && (
        <p className="px-3 py-3 text-xs text-slate-400">No documents yet.</p>
      )}

      {/* Prompt to pick a group when none is selected */}
      {!isTutorialActive && !activeBundleId && !activeArchivedBundle && documents.length > 0 && (
        <p className="px-3 py-3 text-xs text-slate-400 italic">
          Select a working group above to begin.
        </p>
      )}

      {/* Scope tip — shown when a group is active or when an archived bundle is loaded */}
      {(activeBundleId || activeArchivedBundle) && (
        <div className="flex items-center justify-center gap-1.5 px-3 pb-1 pt-3">
          <p className="text-sm font-semibold text-slate-500">Query Scope</p>
          <div className="relative group">
            <span className="flex h-3.5 w-3.5 cursor-default items-center justify-center rounded-full border border-slate-300 text-[9px] font-bold text-slate-400">
              i
            </span>
            <div className="pointer-events-none absolute left-1/2 top-full z-50 mt-1.5 w-56 -translate-x-1/2 rounded-lg bg-slate-800 px-3 py-2 text-[10px] leading-snug text-slate-200 opacity-0 shadow-lg transition-opacity group-hover:opacity-100">
              Select the whole group for broad questions, or individual documents for better speed and accuracy
            </div>
          </div>
        </div>
      )}

      {/* Bundle sections */}
      {visibleBundles.map((bundle) => (
        <BundleSection
          key={bundle.bundle_id}
          bundle={bundle}
          documents={documents}
          scope={scope}
          onScopeChange={onScopeChange}
          onBundleDragStart={handleBundleDragStart}
          onBundleDragOver={handleBundleDragOver}
          onBundleDragEnd={handleBundleDragEnd}
          isDragOver={dragOverBundleId === bundle.bundle_id}
        />
      ))}

      {/* Ungrouped documents */}
      {ungrouped.length > 0 && (
        <>
          {bundles.length > 0 && (
            <p className="px-2 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider text-slate-300">
              Ungrouped
            </p>
          )}
          <div className="space-y-0.5">
            {ungrouped.map((doc) => (
              <DocumentItem
                key={doc.document_id}
                doc={doc}
                isSelected={scope?.type === 'document' && scope.document_id === doc.document_id}
                onSelect={() => onScopeChange({ type: 'document', document_id: doc.document_id, bundle_id: '' })}
                onView={() => doc.filename.endsWith('.xlsx')
                  ? void openExcelFile(doc.document_id)
                  : openViewer({
                    document_id: doc.document_id,
                    document_name: doc.document_name || doc.filename,
                    page_numbers: [1],
                    text: '',
                    chunk_type: 'text',
                    quoted_text: null,
                  })
                }
                onDownload={() => void downloadFile(doc.document_id, doc.filename)}
              />
            ))}
          </div>
        </>
      )}
    </div>
  )
}
