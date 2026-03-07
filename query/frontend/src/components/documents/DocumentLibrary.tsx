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
import { useState, useEffect, useRef } from 'react'
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import { DocumentItem } from './DocumentItem'
import { useTutorial } from '@/context/TutorialContext'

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
  const [expanded, setExpanded] = useState(true)

  // Derive member docs from props (master first as the default initial order).
  const memberDocsFromProps = documents
    .filter((d) => d.bundle_id === bundle.bundle_id)
    .sort((a, b) => {
      if (a.bundle_role === 'master' && b.bundle_role !== 'master') return -1
      if (b.bundle_role === 'master' && a.bundle_role !== 'master') return 1
      return 0
    })

  // Local doc order for drag reordering. Synced when documents prop changes
  // (new doc ingested or removed) without clobbering the user's custom order.
  const [docOrder, setDocOrder] = useState<string[]>(() =>
    memberDocsFromProps.map((d) => d.document_id)
  )
  const dragDocRef = useRef<string | null>(null)
  const [dragOverDocId, setDragOverDocId] = useState<string | null>(null)

  useEffect(() => {
    const incomingIds = documents
      .filter((d) => d.bundle_id === bundle.bundle_id)
      .map((d) => d.document_id)
    setDocOrder((prev) => {
      const validSet = new Set(incomingIds)
      const existingSet = new Set(prev)
      const newIds = incomingIds.filter((id) => !existingSet.has(id))
      return [...prev.filter((id) => validSet.has(id)), ...newIds]
    })
  }, [documents, bundle.bundle_id])

  const orderedDocs = docOrder
    .map((id) => memberDocsFromProps.find((d) => d.document_id === id))
    .filter(Boolean) as DocumentRecord[]

  const isBundleSelected = scope?.type === 'bundle' && scope.bundle_id === bundle.bundle_id
  const isHawaiiBundle = bundle.title.toLowerCase().includes('hawaii')

  function handleBundleToggle() {
    onScopeChange(isBundleSelected ? null : { type: 'bundle', bundle_id: bundle.bundle_id })
  }

  function handleDocToggle(docId: string) {
    if (scope?.type === 'document' && scope.document_id === docId) {
      onScopeChange(null)
    } else if (scope?.type === 'document') {
      onScopeChange({ type: 'documents', document_ids: [scope.document_id, docId] })
    } else if (scope?.type === 'documents') {
      if (scope.document_ids.includes(docId)) {
        const newIds = scope.document_ids.filter((id) => id !== docId)
        if (newIds.length === 0) onScopeChange(null)
        else if (newIds.length === 1) onScopeChange({ type: 'document', document_id: newIds[0] })
        else onScopeChange({ type: 'documents', document_ids: newIds })
      } else {
        onScopeChange({ type: 'documents', document_ids: [...scope.document_ids, docId] })
      }
    } else {
      onScopeChange({ type: 'document', document_id: docId })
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
          <span
            className={`min-w-0 flex-1 truncate text-sm font-semibold ${
              isBundleSelected ? 'text-green-700' : 'text-slate-700'
            }`}
            title={bundle.title}
          >
            {bundle.title}
          </span>
          <span className={`shrink-0 text-xs ${isBundleSelected ? 'text-green-600 font-medium' : 'text-slate-400'}`}>
            ({orderedDocs.length})
          </span>
        </button>
      </div>

      {/* Member documents */}
      {expanded && (
        <div className="ml-4 space-y-0.5 border-l border-slate-200 pl-2">
          {orderedDocs.length === 0 ? (
            <p className="py-1 text-xs text-slate-400 italic">No documents assigned</p>
          ) : (
            orderedDocs.map((doc) => {
              const roleBadge = doc.bundle_role ? BUNDLE_ROLE_BADGES[doc.bundle_role] : null
              const roleColor = doc.bundle_role ? BUNDLE_ROLE_COLORS[doc.bundle_role] : ''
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
                      className={`ml-6 inline-block rounded px-1 py-0.5 text-[9px] font-bold tracking-wide transition-opacity cursor-pointer hover:opacity-70 ${roleColor}`}
                      title={doc.description || undefined}
                    >
                      {roleBadge}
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
                      />
                    </div>
                  </div>
                </div>
              )
            })
          )}
        </div>
      )}
    </div>
  )
}

// ── DocumentLibrary ───────────────────────────────────────────────────────────

interface DocumentLibraryProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
}

export function DocumentLibrary({
  documents,
  bundles,
  isLoading,
  scope,
  onScopeChange,
}: DocumentLibraryProps) {
  const { step } = useTutorial()
  const isTutorialActive = step !== null

  // Local bundle order for drag reordering. Synced when bundles prop changes
  // (new bundle created) without clobbering the user's custom order.
  const [bundleOrder, setBundleOrder] = useState<string[]>(() =>
    bundles.map((b) => b.bundle_id)
  )
  const dragBundleRef = useRef<string | null>(null)
  const [dragOverBundleId, setDragOverBundleId] = useState<string | null>(null)

  useEffect(() => {
    setBundleOrder((prev) => {
      const incomingIds = bundles.map((b) => b.bundle_id)
      const validSet = new Set(incomingIds)
      const existingSet = new Set(prev)
      const newIds = incomingIds.filter((id) => !existingSet.has(id))
      return [...prev.filter((id) => validSet.has(id)), ...newIds]
    })
  }, [bundles])

  // During the tutorial, only show the Hawaii bundle so it's easy to find.
  const visibleBundles = isTutorialActive
    ? bundles.filter((b) => b.title.toLowerCase().includes('hawaii'))
    : (bundleOrder
        .map((id) => bundles.find((b) => b.bundle_id === id))
        .filter(Boolean) as BundleRecord[])

  const ungrouped = isTutorialActive ? [] : documents.filter((d) => !d.bundle_id)

  // ── Bundle drag handlers ────────────────────────────────────────────────────

  function handleBundleDragStart(bundleId: string, _e: React.DragEvent) {
    dragBundleRef.current = bundleId
  }

  function handleBundleDragOver(bundleId: string, e: React.DragEvent) {
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
    if (!dragBundleRef.current || dragBundleRef.current === bundleId) return
    setDragOverBundleId(bundleId)
    // Live-swap bundle order as the user drags across rows.
    setBundleOrder((prev) => {
      const from = prev.indexOf(dragBundleRef.current!)
      const to = prev.indexOf(bundleId)
      if (from === -1 || to === -1) return prev
      const next = [...prev]
      next.splice(from, 1)
      next.splice(to, 0, dragBundleRef.current!)
      return next
    })
  }

  function handleBundleDragEnd() {
    dragBundleRef.current = null
    setDragOverBundleId(null)
  }

  return (
    <div data-tutorial-id="document-sidebar" className="flex-1 overflow-y-auto px-1">
      <div className="flex items-center justify-center gap-1 px-2 pb-1 pt-2">
        <p className="text-sm font-semibold text-slate-500">Search Scope</p>
        <div className="relative group ml-1">
          <span className="flex h-3.5 w-3.5 cursor-default items-center justify-center rounded-full border border-slate-300 text-[9px] font-bold text-slate-400">
            i
          </span>
          <div className="pointer-events-none absolute left-1/2 top-full z-50 mt-1.5 w-56 -translate-x-1/2 rounded-lg bg-slate-800 px-3 py-2 text-[10px] leading-snug text-slate-200 opacity-0 shadow-lg transition-opacity group-hover:opacity-100">
            Select a group for broad questions, or a subset of documents for better speed and accuracy
          </div>
        </div>
      </div>

      {isLoading && documents.length === 0 && (
        <div className="flex items-center gap-2 px-2 py-3 text-xs text-slate-400">
          <div className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
          Loading…
        </div>
      )}

      {!isLoading && documents.length === 0 && (
        <p className="px-2 py-3 text-xs text-slate-400">
          No documents yet.
        </p>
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
                onSelect={() => onScopeChange({ type: 'document', document_id: doc.document_id })}
              />
            ))}
          </div>
        </>
      )}
    </div>
  )
}
