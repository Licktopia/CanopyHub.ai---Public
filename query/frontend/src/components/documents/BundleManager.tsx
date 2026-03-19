/**
 * Modal for creating bundles and assigning documents to them.
 *
 * Capabilities:
 *   - Create a new bundle (name input + submit)
 *   - Assign an unassigned document to a bundle with bundle_role, role, description
 *   - Delete a bundle with confirmation (keep docs vs delete all)
 */
import { useState } from 'react'
import type { AssignDocumentRequest, BundleRecord, BundleRole, DocumentRecord, ProgramType } from '@/types/api'
import { PROGRAM_LABELS } from '@/types/api'

const ROLE_LABELS: Record<BundleRole, string> = {
  master:     'Master (main SIP document)',
  appendix:   'Appendix',
  supporting: 'Supporting (EPA proposal, RTC, etc.)',
}

interface BundleManagerProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  onClose: () => void
  onCreateBundle: (title: string, program: ProgramType) => Promise<BundleRecord>
  onDeleteBundle: (bundleId: string, deleteDocuments: boolean) => Promise<void>
  onAssignToBundle: (documentId: string, req: AssignDocumentRequest) => Promise<void>
  onRemoveFromBundle: (documentId: string) => Promise<void>
}

type DeleteMode = 'keep' | 'delete-all'

export function BundleManager({
  documents,
  bundles,
  onClose,
  onCreateBundle,
  onDeleteBundle,
  onAssignToBundle,
}: BundleManagerProps) {
  // Create bundle state
  const [newBundleTitle, setNewBundleTitle] = useState('')
  const [newBundleProgram, setNewBundleProgram] = useState<ProgramType>('regional_haze')
  const [isCreating, setIsCreating] = useState(false)

  // Assign document state
  const [selectedDocId, setSelectedDocId] = useState('')
  const [selectedBundleId, setSelectedBundleId] = useState('')
  const [bundleRole, setBundleRole] = useState<BundleRole>('appendix')
  const [roleLabel, setRoleLabel] = useState('')
  const [descriptionText, setDescriptionText] = useState('')
  const [isAssigning, setIsAssigning] = useState(false)

  // Assign error
  const [assignError, setAssignError] = useState<string | null>(null)

  // Delete bundle confirmation state
  const [deletingBundleId, setDeletingBundleId] = useState<string | null>(null)
  const [deleteMode, setDeleteMode] = useState<DeleteMode>('keep')
  const [isDeleting, setIsDeleting] = useState(false)

  const bundleMemberIds = new Set(bundles.flatMap(b => b.documents.map(bd => bd.document_id)))
  const unassignedDocs = documents.filter((d) => !bundleMemberIds.has(d.document_id))
  const deletingBundle = bundles.find((b) => b.bundle_id === deletingBundleId)

  async function handleCreateBundle() {
    if (!newBundleTitle.trim()) return
    setIsCreating(true)
    try {
      const bundle = await onCreateBundle(newBundleTitle.trim(), newBundleProgram)
      setNewBundleTitle('')
      setNewBundleProgram('regional_haze')
      // Auto-select the new bundle for assignment
      setSelectedBundleId(bundle.bundle_id)
    } finally {
      setIsCreating(false)
    }
  }

  async function handleAssign() {
    if (!selectedDocId || !selectedBundleId) return
    setIsAssigning(true)
    setAssignError(null)
    try {
      await onAssignToBundle(selectedDocId, {
        bundle_id: selectedBundleId,
        bundle_role: bundleRole,
        role: roleLabel.trim() || null,
        description: (bundleRole === 'supporting' && descriptionText.trim())
          ? descriptionText.trim()
          : null,
      })
      setSelectedDocId('')
      setRoleLabel('')
      setDescriptionText('')
    } catch (err) {
      setAssignError(err instanceof Error ? err.message : 'Assignment failed')
    } finally {
      setIsAssigning(false)
    }
  }

  async function handleDeleteConfirm() {
    if (!deletingBundleId) return
    setIsDeleting(true)
    try {
      await onDeleteBundle(deletingBundleId, deleteMode === 'delete-all')
      setDeletingBundleId(null)
    } finally {
      setIsDeleting(false)
    }
  }

  return (
    // Backdrop
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40"
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div className="relative w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-2xl bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <h2 className="text-base font-semibold text-slate-800">Manage Working Groups</h2>
          <button onClick={onClose} className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600">
            <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="space-y-6 px-6 py-5">
          {/* ── Create bundle ─────────────────────────────────── */}
          <section>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
              Create New Working Group
            </h3>
            <div className="flex gap-2">
              <input
                type="text"
                value={newBundleTitle}
                onChange={(e) => setNewBundleTitle(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') void handleCreateBundle() }}
                placeholder="e.g. Hawaii 2024 Regional Haze SIP"
                className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-blue-400 focus:outline-none focus:ring-2 focus:ring-blue-100"
              />
              <select
                value={newBundleProgram}
                onChange={(e) => setNewBundleProgram(e.target.value as ProgramType)}
                className="rounded-lg border border-slate-200 px-2 py-2 text-sm text-slate-700 focus:border-blue-400 focus:outline-none focus:ring-2 focus:ring-blue-100 bg-white"
              >
                {(Object.entries(PROGRAM_LABELS) as [ProgramType, string][]).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
              <button
                onClick={() => void handleCreateBundle()}
                disabled={!newBundleTitle.trim() || isCreating}
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-400"
              >
                {isCreating ? 'Creating…' : 'Create'}
              </button>
            </div>
          </section>

          {/* ── Assign document to bundle ─────────────────────── */}
          {bundles.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                Assign Document to Working Group
              </h3>
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-600">Document</label>
                    <select
                      value={selectedDocId}
                      onChange={(e) => setSelectedDocId(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 px-2 py-2 text-xs text-slate-700 focus:border-blue-400 focus:outline-none"
                    >
                      <option value="">Select a document…</option>
                      {unassignedDocs.map((doc) => (
                        <option key={doc.document_id} value={doc.document_id}>
                          {doc.filename}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-600">Working Group</label>
                    <select
                      value={selectedBundleId}
                      onChange={(e) => setSelectedBundleId(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 px-2 py-2 text-xs text-slate-700 focus:border-blue-400 focus:outline-none"
                    >
                      <option value="">Select a working group…</option>
                      {bundles.map((b) => (
                        <option key={b.bundle_id} value={b.bundle_id}>
                          {b.title}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">Role in working group</label>
                  <select
                    value={bundleRole}
                    onChange={(e) => setBundleRole(e.target.value as BundleRole)}
                    className="w-full rounded-lg border border-slate-200 px-2 py-2 text-xs text-slate-700 focus:border-blue-400 focus:outline-none"
                  >
                    {(Object.entries(ROLE_LABELS) as [BundleRole, string][]).map(([val, label]) => (
                      <option key={val} value={val}>{label}</option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">
                    Role label <span className="text-slate-400 font-normal">(optional)</span>
                  </label>
                  <input
                    type="text"
                    value={roleLabel}
                    onChange={(e) => setRoleLabel(e.target.value)}
                    placeholder={
                      bundleRole === 'appendix' ? 'e.g. Appendix A — Emissions Inventory'
                      : bundleRole === 'supporting' ? 'e.g. EPA Proposal'
                      : 'e.g. Main SIP Document'
                    }
                    className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-700 placeholder-slate-400 focus:border-blue-400 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                {bundleRole === 'supporting' && (
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-600">
                      Description <span className="text-slate-400 font-normal">(injected into AI context)</span>
                    </label>
                    <textarea
                      value={descriptionText}
                      onChange={(e) => setDescriptionText(e.target.value)}
                      rows={3}
                      placeholder="e.g. EPA's 2023 proposal to partially approve the Hawaii Regional Haze SIP, covering facilities X and Y."
                      className="w-full resize-none rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-700 placeholder-slate-400 focus:border-blue-400 focus:outline-none focus:ring-2 focus:ring-blue-100"
                    />
                  </div>
                )}

                <button
                  onClick={() => void handleAssign()}
                  disabled={!selectedDocId || !selectedBundleId || isAssigning}
                  className="w-full rounded-lg bg-blue-600 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-400"
                >
                  {isAssigning ? 'Assigning…' : 'Assign to Working Group'}
                </button>
                {assignError && (
                  <p className="text-xs text-red-600 mt-1">{assignError}</p>
                )}
              </div>
            </section>
          )}

          {/* ── Existing bundles ──────────────────────────────── */}
          {bundles.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                Existing Working Groups
              </h3>
              <div className="space-y-2">
                {bundles.map((bundle) => (
                  <div key={bundle.bundle_id} className="flex items-center gap-3 rounded-lg border border-slate-200 px-3 py-2">
                    <svg className="h-4 w-4 shrink-0 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
                    </svg>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-xs font-medium text-slate-700">{bundle.title}</p>
                      <p className="text-xs text-slate-400">{bundle.documents.length} document{bundle.documents.length !== 1 ? 's' : ''}</p>
                    </div>
                    <button
                      onClick={() => { setDeletingBundleId(bundle.bundle_id); setDeleteMode('keep') }}
                      className="shrink-0 rounded px-2 py-1 text-xs text-red-500 hover:bg-red-50"
                    >
                      Delete
                    </button>
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>

        {/* ── Delete confirmation dialog ────────────────────────── */}
        {deletingBundleId && deletingBundle && (
          <div className="fixed inset-0 z-60 flex items-center justify-center bg-black/50">
            <div className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-2xl">
              <h3 className="mb-1 text-base font-semibold text-slate-800">Delete working group?</h3>
              <p className="mb-4 text-sm text-slate-600">
                <strong>{deletingBundle.title}</strong> has {deletingBundle.documents.length} document{deletingBundle.documents.length !== 1 ? 's' : ''}.
                What should happen to them?
              </p>
              <div className="mb-4 space-y-2">
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="deleteMode"
                    value="keep"
                    checked={deleteMode === 'keep'}
                    onChange={() => setDeleteMode('keep')}
                    className="mt-0.5"
                  />
                  <div>
                    <p className="text-sm font-medium text-slate-700">Keep documents (standalone)</p>
                    <p className="text-xs text-slate-500">Documents remain indexed but are no longer grouped.</p>
                  </div>
                </label>
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="deleteMode"
                    value="delete-all"
                    checked={deleteMode === 'delete-all'}
                    onChange={() => setDeleteMode('delete-all')}
                    className="mt-0.5"
                  />
                  <div>
                    <p className="text-sm font-medium text-red-600">Delete working group + all documents</p>
                    <p className="text-xs text-slate-500">All documents are permanently removed from all stores.</p>
                  </div>
                </label>
              </div>
              <div className="flex gap-2">
                <button
                  onClick={handleDeleteConfirm}
                  disabled={isDeleting}
                  className="flex-1 rounded-lg bg-red-600 py-2 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50"
                >
                  {isDeleting ? 'Deleting…' : 'Confirm Delete'}
                </button>
                <button
                  onClick={() => setDeletingBundleId(null)}
                  disabled={isDeleting}
                  className="flex-1 rounded-lg border border-slate-200 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50"
                >
                  Cancel
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
