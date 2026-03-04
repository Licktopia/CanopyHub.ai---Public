/**
 * Modal for creating bundles and assigning documents to them.
 */
import { useState } from 'react'
import type { AssignDocumentRequest, BundleRecord, BundleRole, DocumentRecord } from '@/types/api'

const ROLE_LABELS: Record<BundleRole, string> = {
  master:     'Master (main SIP document)',
  appendix:   'Appendix',
  supporting: 'Supporting (EPA proposal, RTC, etc.)',
}

interface BundleManagerProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  onClose: () => void
  onCreateBundle: (title: string) => Promise<BundleRecord>
  onAssignToBundle: (documentId: string, req: AssignDocumentRequest) => Promise<void>
}

export function BundleManager({
  documents,
  bundles,
  onClose,
  onCreateBundle,
  onAssignToBundle,
}: BundleManagerProps) {
  const [newBundleTitle, setNewBundleTitle] = useState('')
  const [isCreating, setIsCreating] = useState(false)

  const [selectedDocId, setSelectedDocId] = useState('')
  const [selectedBundleId, setSelectedBundleId] = useState('')
  const [bundleRole, setBundleRole] = useState<BundleRole>('appendix')
  const [roleLabel, setRoleLabel] = useState('')
  const [descriptionText, setDescriptionText] = useState('')
  const [isAssigning, setIsAssigning] = useState(false)
  const [assignError, setAssignError] = useState<string | null>(null)

  const unassignedDocs = documents.filter((d) => !d.bundle_id)

  async function handleCreateBundle() {
    if (!newBundleTitle.trim()) return
    setIsCreating(true)
    try {
      const bundle = await onCreateBundle(newBundleTitle.trim())
      setNewBundleTitle('')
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

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40"
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div className="relative w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-2xl bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
          <h2 className="text-base font-semibold text-slate-800">Manage Bundles</h2>
          <button onClick={onClose} className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600">
            <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        <div className="space-y-6 px-6 py-5">
          {/* Create bundle */}
          <section>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
              Create New Bundle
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
              <button
                onClick={() => void handleCreateBundle()}
                disabled={!newBundleTitle.trim() || isCreating}
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-400"
              >
                {isCreating ? 'Creating…' : 'Create'}
              </button>
            </div>
          </section>

          {/* Assign document to bundle */}
          {bundles.length > 0 && unassignedDocs.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                Assign Document to Bundle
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
                        <option key={doc.document_id} value={doc.document_id}>{doc.filename}</option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-600">Bundle</label>
                    <select
                      value={selectedBundleId}
                      onChange={(e) => setSelectedBundleId(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 px-2 py-2 text-xs text-slate-700 focus:border-blue-400 focus:outline-none"
                    >
                      <option value="">Select a bundle…</option>
                      {bundles.map((b) => (
                        <option key={b.bundle_id} value={b.bundle_id}>{b.title}</option>
                      ))}
                    </select>
                  </div>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">Role in bundle</label>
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
                      placeholder="e.g. EPA's 2023 proposal to partially approve the Hawaii Regional Haze SIP."
                      className="w-full resize-none rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-700 placeholder-slate-400 focus:border-blue-400 focus:outline-none focus:ring-2 focus:ring-blue-100"
                    />
                  </div>
                )}

                <button
                  onClick={() => void handleAssign()}
                  disabled={!selectedDocId || !selectedBundleId || isAssigning}
                  className="w-full rounded-lg bg-blue-600 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-400"
                >
                  {isAssigning ? 'Assigning…' : 'Assign to Bundle'}
                </button>
                {assignError && <p className="text-xs text-red-600 mt-1">{assignError}</p>}
              </div>
            </section>
          )}

          {bundles.length === 0 && (
            <p className="text-sm text-slate-400">No bundles yet. Create one above to group related documents.</p>
          )}
        </div>
      </div>
    </div>
  )
}
