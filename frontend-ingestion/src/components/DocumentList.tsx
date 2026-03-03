/**
 * Full document list with management actions.
 *
 * Shows bundles (collapsible) and ungrouped documents.
 * Each document has a delete button with confirmation.
 * Bundle members also have an "Ungroup" button to remove them from the bundle.
 */
import { useState } from 'react'
import type { BundleRecord, DocumentRecord } from '@/types/api'

const DOC_TYPE_LABELS: Record<string, string> = {
  regional_haze_sip: 'SIP',
  epa_proposal: 'Proposal',
  epa_final_rule: 'Final Rule',
  rtc: 'RTC',
  unknown: '',
}

const BUNDLE_ROLE_BADGES: Record<string, string> = {
  master:     'MASTER',
  appendix:   'APPENDIX',
  supporting: 'SUPPORTING',
}
const BUNDLE_ROLE_COLORS: Record<string, string> = {
  master:     'bg-amber-100 text-amber-700',
  appendix:   'bg-blue-100 text-blue-700',
  supporting: 'bg-purple-100 text-purple-700',
}

// ── Single document row ────────────────────────────────────────────────────────

interface DocumentRowProps {
  doc: DocumentRecord
  onDelete: (id: string) => void
  onRemoveFromBundle?: (id: string) => void
  showBundleActions?: boolean
}

function DocumentRow({ doc, onDelete, onRemoveFromBundle, showBundleActions }: DocumentRowProps) {
  const [confirming, setConfirming] = useState(false)
  const label = DOC_TYPE_LABELS[doc.document_type] ?? ''

  return (
    <div className="group flex items-center gap-3 rounded-lg border border-slate-200 bg-white px-3 py-2.5 hover:border-slate-300">
      <svg className="h-4 w-4 shrink-0 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
      </svg>

      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium text-slate-700" title={doc.filename}>
          {doc.filename}
        </p>
        <p className="text-xs text-slate-400">
          {doc.page_count}p · {doc.chunk_count} chunks{label ? ` · ${label}` : ''}
        </p>
        {doc.role && (
          <p className="truncate text-xs text-slate-500 italic" title={doc.role}>{doc.role}</p>
        )}
      </div>

      <div onClick={(e) => e.stopPropagation()} className="flex shrink-0 items-center gap-1">
        {!confirming ? (
          <>
            {showBundleActions && onRemoveFromBundle && (
              <button
                onClick={() => onRemoveFromBundle(doc.document_id)}
                className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-100 hover:text-amber-600 transition-colors"
                title="Remove from bundle"
              >
                Ungroup
              </button>
            )}
            <button
              onClick={() => setConfirming(true)}
              className="rounded p-1 text-slate-300 hover:text-red-400 transition-colors"
              title="Delete document"
            >
              <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
              </svg>
            </button>
          </>
        ) : (
          <>
            <button
              onClick={() => onDelete(doc.document_id)}
              className="rounded px-2 py-1 text-xs font-medium text-red-600 hover:bg-red-50"
            >
              Delete
            </button>
            <button
              onClick={() => setConfirming(false)}
              className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-100"
            >
              Cancel
            </button>
          </>
        )}
      </div>
    </div>
  )
}

// ── Bundle section ─────────────────────────────────────────────────────────────

interface BundleSectionProps {
  bundle: BundleRecord
  documents: DocumentRecord[]
  onDeleteBundle: (bundleId: string) => void
  onDelete: (id: string) => void
  onRemoveFromBundle: (id: string) => void
}

type DeleteMode = 'keep' | 'delete-all'

function BundleSection({ bundle, documents, onDeleteBundle, onDelete, onRemoveFromBundle }: BundleSectionProps) {
  const [expanded, setExpanded] = useState(true)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [deleteMode, setDeleteMode] = useState<DeleteMode>('keep')
  const memberDocs = documents.filter((d) => d.bundle_id === bundle.bundle_id)

  return (
    <div className="rounded-xl border border-amber-200 bg-amber-50/40">
      {/* Bundle header */}
      <div className="flex items-center gap-2 px-3 py-2.5">
        <button
          onClick={() => setExpanded((v) => !v)}
          className="shrink-0 text-slate-400 hover:text-slate-600"
        >
          <svg
            className={`h-3.5 w-3.5 transition-transform ${expanded ? 'rotate-90' : ''}`}
            fill="none" viewBox="0 0 24 24" stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
          </svg>
        </button>

        <svg className="h-4 w-4 shrink-0 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
        </svg>

        <span className="min-w-0 flex-1 truncate text-sm font-semibold text-slate-700" title={bundle.title}>
          {bundle.title}
        </span>
        <span className="shrink-0 text-xs text-slate-400">{memberDocs.length} doc{memberDocs.length !== 1 ? 's' : ''}</span>

        <button
          onClick={() => { setConfirmingDelete(true); setDeleteMode('keep') }}
          className="shrink-0 rounded px-2 py-1 text-xs text-red-400 hover:bg-red-50 hover:text-red-600 transition-colors"
        >
          Delete bundle
        </button>
      </div>

      {/* Member documents */}
      {expanded && (
        <div className="border-t border-amber-200 px-3 py-2 space-y-1.5">
          {memberDocs.length === 0 ? (
            <p className="py-1 text-xs text-slate-400 italic">No documents assigned to this bundle.</p>
          ) : (
            memberDocs.map((doc) => {
              const roleBadge = doc.bundle_role ? BUNDLE_ROLE_BADGES[doc.bundle_role] : null
              const roleColor = doc.bundle_role ? BUNDLE_ROLE_COLORS[doc.bundle_role] : ''
              return (
                <div key={doc.document_id}>
                  {roleBadge && (
                    <span className={`mb-0.5 inline-block rounded px-1 py-0.5 text-[9px] font-bold tracking-wide ${roleColor}`}>
                      {roleBadge}
                    </span>
                  )}
                  <DocumentRow
                    doc={doc}
                    onDelete={onDelete}
                    onRemoveFromBundle={onRemoveFromBundle}
                    showBundleActions
                  />
                </div>
              )
            })
          )}
        </div>
      )}

      {/* Bundle delete confirmation overlay */}
      {confirmingDelete && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-2xl">
            <h3 className="mb-1 text-base font-semibold text-slate-800">Delete bundle?</h3>
            <p className="mb-4 text-sm text-slate-600">
              <strong>{bundle.title}</strong> has {memberDocs.length} document{memberDocs.length !== 1 ? 's' : ''}. What should happen to them?
            </p>
            <div className="mb-4 space-y-2">
              <label className="flex items-start gap-2 cursor-pointer">
                <input type="radio" name="deleteMode" value="keep" checked={deleteMode === 'keep'} onChange={() => setDeleteMode('keep')} className="mt-0.5" />
                <div>
                  <p className="text-sm font-medium text-slate-700">Keep documents (standalone)</p>
                  <p className="text-xs text-slate-500">Documents remain indexed but are no longer grouped.</p>
                </div>
              </label>
              <label className="flex items-start gap-2 cursor-pointer">
                <input type="radio" name="deleteMode" value="delete-all" checked={deleteMode === 'delete-all'} onChange={() => setDeleteMode('delete-all')} className="mt-0.5" />
                <div>
                  <p className="text-sm font-medium text-red-600">Delete bundle + all documents</p>
                  <p className="text-xs text-slate-500">All documents are permanently removed.</p>
                </div>
              </label>
            </div>
            <div className="flex gap-2">
              <button onClick={() => { onDeleteBundle(bundle.bundle_id + (deleteMode === 'delete-all' ? ':delete' : ':keep')); setConfirmingDelete(false) }}
                className="flex-1 rounded-lg bg-red-600 py-2 text-sm font-medium text-white hover:bg-red-700">
                Confirm Delete
              </button>
              <button onClick={() => setConfirmingDelete(false)}
                className="flex-1 rounded-lg border border-slate-200 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50">
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── DocumentList ───────────────────────────────────────────────────────────────

interface DocumentListProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  onDelete: (id: string) => void
  onDeleteBundle: (bundleId: string, deleteDocuments: boolean) => Promise<void>
  onRemoveFromBundle: (id: string) => void
}

export function DocumentList({
  documents,
  bundles,
  isLoading,
  onDelete,
  onDeleteBundle,
  onRemoveFromBundle,
}: DocumentListProps) {
  const ungrouped = documents.filter((d) => !d.bundle_id)

  // BundleSection encodes deleteMode in the bundleId string with a suffix —
  // unpack it here to call the real onDeleteBundle callback.
  function handleBundleDelete(encodedId: string) {
    const [bundleId, mode] = encodedId.split(':')
    void onDeleteBundle(bundleId, mode === 'delete')
  }

  if (isLoading && documents.length === 0) {
    return (
      <div className="flex items-center gap-2 py-8 text-sm text-slate-400">
        <div className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
        Loading documents…
      </div>
    )
  }

  if (!isLoading && documents.length === 0) {
    return (
      <p className="py-8 text-center text-sm text-slate-400">
        No documents yet. Upload a PDF above to get started.
      </p>
    )
  }

  return (
    <div className="space-y-3">
      {/* Bundles */}
      {bundles.map((bundle) => (
        <BundleSection
          key={bundle.bundle_id}
          bundle={bundle}
          documents={documents}
          onDeleteBundle={handleBundleDelete}
          onDelete={onDelete}
          onRemoveFromBundle={onRemoveFromBundle}
        />
      ))}

      {/* Ungrouped documents */}
      {ungrouped.length > 0 && (
        <div>
          {bundles.length > 0 && (
            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
              Ungrouped documents
            </p>
          )}
          <div className="space-y-1.5">
            {ungrouped.map((doc) => (
              <DocumentRow key={doc.document_id} doc={doc} onDelete={onDelete} />
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
