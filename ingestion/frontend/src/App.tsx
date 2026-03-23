/**
 * Root component for the Document Manager app.
 *
 * Full-page layout:
 *   - Header: app title + "Open Research Assistant" link to query app + user/logout
 *   - Upload zone (drag-and-drop) with live ingestion progress
 *   - Manage Bundles button -> modal
 *   - Document list with full CRUD: delete documents, manage bundles
 *
 * Access control: only users with is_document_manager=true can use this app.
 * The app checks this proactively via GET /api/me and shows an access-denied
 * message if the user is not a document manager.
 */
import { useEffect, useMemo, useState } from 'react'
import { useDocuments } from '@/hooks/useDocuments'
import { useAuth } from '@/hooks/useAuth'
import { DocumentUpload } from '@/components/DocumentUpload'
import { DocumentList, DocumentRow } from '@/components/DocumentList'
import { FilterBar } from '@/components/FilterBar'
import client, { setActiveAccountId } from '@/api/client'
import { listBundles } from '@/api/documents'
import { LANDING_URL } from '@/auth/cognitoConfig'
import type { BundleRecord, ProgramType } from '@/types/api'
import { PROGRAM_LABELS } from '@/types/api'

export default function App() {
  const { isAuthenticated, isLoading, logout } = useAuth()

  // Loading state while checking Cognito session
  if (isLoading) {
    return (
      <div className="flex h-screen items-center justify-center bg-slate-50">
        <p className="text-sm text-slate-400">Checking authentication...</p>
      </div>
    )
  }

  // Not authenticated — show sign-in prompt (don't redirect)
  if (!isAuthenticated) {
    return <NotAuthenticated />
  }

  return <AuthenticatedApp logout={logout} />
}

// --- Not authenticated — prompt to sign in ---

function NotAuthenticated() {
  const currentUrl = window.location.href
  const loginUrl = `${LANDING_URL}?redirect=${encodeURIComponent(currentUrl)}#/login`

  return (
    <div className="flex h-screen items-center justify-center bg-slate-50">
      <div className="w-full max-w-sm rounded-xl border border-slate-200 bg-white p-8 shadow-sm text-center">
        <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-slate-100">
          <svg className="h-6 w-6 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z" />
          </svg>
        </div>
        <h2 className="text-lg font-semibold text-slate-800">Sign In Required</h2>
        <p className="mt-2 text-sm text-slate-500">
          You need to sign in to access the Document Manager.
        </p>
        <a
          href={loginUrl}
          className="mt-4 inline-block rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] transition-colors"
        >
          Sign In
        </a>
      </div>
    </div>
  )
}

// --- Access denied page for non-document-managers ---

function AccessDenied({ logout }: { logout: () => void }) {
  return (
    <div className="flex h-screen items-center justify-center bg-slate-50">
      <div className="w-full max-w-sm rounded-xl border border-slate-200 bg-white p-8 shadow-sm text-center">
        <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-red-50">
          <svg className="h-6 w-6 text-red-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-2.5L13.732 4c-.77-.833-1.964-.833-2.732 0L4.082 16.5c-.77.833.192 2.5 1.732 2.5z" />
          </svg>
        </div>
        <h2 className="text-lg font-semibold text-slate-800">Access Denied</h2>
        <p className="mt-2 text-sm text-slate-500">
          You don't have document manager permissions. Contact an administrator to request access.
        </p>
        <div className="mt-4 flex flex-col gap-2">
          <button
            onClick={logout}
            className="rounded-lg border border-slate-200 px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50 transition-colors"
          >
            Sign out
          </button>
        </div>
      </div>
    </div>
  )
}

// --- Authenticated app with document manager check ---

function AuthenticatedApp({ logout }: { logout: () => void }) {
  const [accessState, setAccessState] = useState<'loading' | 'granted' | 'denied'>('loading')
  const [userEmail, setUserEmail] = useState<string | null>(null)

  // Check if user is a document manager before showing the app
  useEffect(() => {
    async function checkAccess() {
      try {
        const res = await client.get<{
          is_document_manager: boolean
          email: string
          accounts: { account_id: string }[]
        }>('/me')

        setUserEmail(res.data.email)

        // Set active account for X-Account-Id header
        const accountId = res.data.accounts[0]?.account_id ?? null
        setActiveAccountId(accountId)

        if (res.data.is_document_manager) {
          setAccessState('granted')
        } else {
          setAccessState('denied')
        }
      } catch {
        // If profile fetch fails, let the app proceed — backend will 403 on actual requests
        setAccessState('granted')
      }
    }

    checkAccess()
  }, [])

  if (accessState === 'loading') {
    return (
      <div className="flex h-screen items-center justify-center bg-slate-50">
        <p className="text-sm text-slate-400">Checking permissions...</p>
      </div>
    )
  }

  if (accessState === 'denied') {
    return <AccessDenied logout={logout} />
  }

  return <DocumentManagerApp logout={logout} userEmail={userEmail} />
}

// --- Main document manager UI ---

function DocumentManagerApp({ logout }: { logout: () => void; userEmail?: string | null }) {
  const {
    documents,
    bundles,
    isLoading,
    activeJobCount,
    jobs,
    fetchDocuments,
    fetchBundles,
    upload,
    dismissJob,
    cancelJob,
    retryJob,
    remove,
    createBundle,
    removeBundle,
    promoteBundle,
    updateDocumentName,
    updateBundleTitle,
    assignToBundle,
    removeFromBundle,
    updateQualityNotes,
    updateCitationMetadata,
  } = useDocuments()

  const [showArchived, setShowArchived] = useState(false)
  const [archivedBundles, setArchivedBundles] = useState<BundleRecord[]>([])
  const [creatingBundle, setCreatingBundle] = useState(false)
  const [newBundleTitle, setNewBundleTitle] = useState('')
  const [newBundleProgram, setNewBundleProgram] = useState<ProgramType>('regional_haze')
  const [searchText, setSearchText] = useState('')
  // Supersede flow: holds the bundle being replaced while the confirmation modal is open.
  const [supersedingBundle, setSupersedingBundle] = useState<BundleRecord | null>(null)
  const [newVersionTitle, setNewVersionTitle] = useState('')
  const [newVersionProgram, setNewVersionProgram] = useState<ProgramType>('regional_haze')
  const [superseding, setSuperseding] = useState(false)
  // Which docs from the old bundle to carry over (doc_id → true/false). Defaults to all checked.
  const [carryOverDocs, setCarryOverDocs] = useState<Record<string, boolean>>({})

  // All document IDs that belong to at least one bundle.
  const docInBundleIds = useMemo(
    () => new Set(bundles.flatMap(b => b.documents.map(bd => bd.document_id))),
    [bundles],
  )

  // Search filters on group name — bundles filter first, docs follow their group.
  const filteredBundles = useMemo(() => {
    if (!searchText.trim()) return bundles
    const q = searchText.toLowerCase()
    return bundles.filter(b => b.title.toLowerCase().includes(q))
  }, [bundles, searchText])

  const filteredDocs = useMemo(
    () => documents.filter(d =>
      !docInBundleIds.has(d.document_id) ||
      filteredBundles.some(b => b.documents.some(bd => bd.document_id === d.document_id))
    ),
    [documents, docInBundleIds, filteredBundles],
  )

  const standaloneDocs = useMemo(
    () => documents.filter(d => !docInBundleIds.has(d.document_id)),
    [documents, docInBundleIds],
  )

  useEffect(() => {
    void Promise.all([fetchDocuments(), fetchBundles()])
  }, [fetchDocuments, fetchBundles])

  return (
    <div className="min-h-screen bg-slate-50">
      {/* Header */}
      <header className="border-b border-slate-200 bg-white px-6 py-4">
        <div className="mx-auto flex max-w-6xl items-center gap-4">
          <div className="flex items-center gap-3">
            <img src="/logo.png" alt="SIP Squirrel" className="h-10 w-10 object-contain mix-blend-multiply flex-shrink-0" />
            <div>
              <h1 className="text-xl font-semibold leading-tight" style={{ fontFamily: "'Cormorant Garamond', serif" }}>
                <span className="text-[#2B6B2B]">SIP</span>
                <span className="text-[#78621C]"> Squirrel</span>
                <span className="ml-2 text-base font-light text-slate-400">— Document Manager</span>
              </h1>
              <p className="text-[10px] font-light text-[#1a2e1a] tracking-widest uppercase mt-0.5" style={{ fontFamily: "'Cormorant Garamond', serif" }}>
                Regulatory Document Research Assistant
              </p>
            </div>
          </div>

          <div className="ml-auto flex items-center gap-3">
<button
              onClick={logout}
              className="text-xs text-slate-400 hover:text-slate-600 transition-colors"
            >
              Sign out
            </button>
            <a
              href="https://canopyhub.ai"
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center gap-1"
            >
              <img src="/canopyhub-logo.png" alt="" className="h-10 w-10 object-contain" />
              <span className="text-base font-light tracking-tight" style={{ fontFamily: "'Cormorant Garamond', serif" }}>
                <span className="text-[#2B6B2B]">Canopy</span>
                <span className="text-[#1a2e1a]">Hub</span>
                <span className="text-[#C9A227]">.ai</span>
              </span>
            </a>
          </div>
        </div>
      </header>

      {/* Main content — three-column layout */}
      <main className="mx-auto max-w-7xl px-6 py-8">
        <div className="grid grid-cols-[300px_1fr_260px] gap-10 items-start">

          {/* Column 1: upload + job queue */}
          <aside className="sticky top-8 space-y-2">
            <h2 className="mb-3 text-center text-sm font-semibold uppercase tracking-wider text-slate-400">Upload</h2>
            <DocumentUpload
              onUpload={upload}
              jobs={jobs}
              onDismiss={dismissJob}
              onCancel={cancelJob}
              onRetry={retryJob}
              activeJobCount={activeJobCount}
            />
          </aside>

          {/* Column 2: document groups */}
          <section className="min-w-0">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
                  Working Groups ({bundles.length})
                </h2>
                <button
                  onClick={async () => {
                    const next = !showArchived
                    setShowArchived(next)
                    if (next) {
                      const all = await listBundles(true, true)
                      setArchivedBundles(all.filter(b => b.superseded_at !== null))
                    } else {
                      setArchivedBundles([])
                    }
                  }}
                  className={`text-[10px] rounded px-1.5 py-0.5 border transition-colors ${
                    showArchived
                      ? 'border-slate-400 bg-slate-100 text-slate-600'
                      : 'border-slate-200 text-slate-400 hover:border-slate-300 hover:text-slate-500'
                  }`}
                >
                  {showArchived ? 'Hide archived' : 'Show archived'}
                </button>
              </div>
              {creatingBundle ? (
                <form
                  className="flex items-center gap-1.5"
                  onSubmit={async e => {
                    e.preventDefault()
                    const title = newBundleTitle.trim()
                    if (title) await createBundle(title, newBundleProgram)
                    setCreatingBundle(false)
                    setNewBundleTitle('')
                    setNewBundleProgram('regional_haze')
                  }}
                >
                  <input
                    autoFocus
                    value={newBundleTitle}
                    onChange={e => setNewBundleTitle(e.target.value)}
                    placeholder="Group name…"
                    className="rounded-lg border border-amber-300 px-2.5 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-1 focus:ring-amber-400 w-40"
                  />
                  <select
                    value={newBundleProgram}
                    onChange={e => setNewBundleProgram(e.target.value as ProgramType)}
                    className="rounded-lg border border-amber-300 px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-1 focus:ring-amber-400 bg-white"
                  >
                    {(Object.entries(PROGRAM_LABELS) as [ProgramType, string][]).map(([value, label]) => (
                      <option key={value} value={value}>{label}</option>
                    ))}
                  </select>
                  <button
                    type="submit"
                    disabled={!newBundleTitle.trim()}
                    className="rounded-lg bg-amber-500 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-600 disabled:opacity-40 transition-colors"
                  >
                    Create
                  </button>
                  <button
                    type="button"
                    onClick={() => { setCreatingBundle(false); setNewBundleTitle(''); setNewBundleProgram('regional_haze') }}
                    className="rounded-lg border border-slate-200 px-2 py-1.5 text-xs text-slate-400 hover:bg-slate-50 transition-colors"
                  >
                    Cancel
                  </button>
                </form>
              ) : (
                <button
                  onClick={() => setCreatingBundle(true)}
                  className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 hover:border-amber-300 hover:bg-amber-50 hover:text-amber-700 transition-colors"
                >
                  <svg className="h-3.5 w-3.5 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
                  </svg>
                  New Working Group
                </button>
              )}
            </div>
            {bundles.length > 0 && (
              <div className="mb-3">
                <FilterBar searchText={searchText} onSearchChange={setSearchText} />
              </div>
            )}

            <DocumentList
              documents={filteredDocs}
              bundles={filteredBundles}
              isLoading={isLoading}
              onDelete={remove}
              onDeleteBundle={removeBundle}
              onUpdateDocument={updateDocumentName}
              onUpdateBundleTitle={updateBundleTitle}
              onAssignToBundle={assignToBundle}
              onRemoveFromBundle={removeFromBundle}
              onUpdateQualityNotes={updateQualityNotes}
              onUpdateCitationMetadata={updateCitationMetadata}
              onPromoteBundle={promoteBundle}
              onNewVersion={(bundle) => {
                setSupersedingBundle(bundle)
                setNewVersionTitle(bundle.title)
                setNewVersionProgram(bundle.program)
                // Pre-check all documents for carry-over.
                setCarryOverDocs(Object.fromEntries(bundle.documents.map(d => [d.document_id, true])))
              }}
            />

            {/* Archived bundles */}
            {showArchived && archivedBundles.length > 0 && (
              <div className="mt-4">
                <p className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-slate-300">Archived</p>
                <DocumentList
                  documents={documents}
                  bundles={archivedBundles}
                  isLoading={false}
                  onDelete={remove}
                  onDeleteBundle={removeBundle}
                  onUpdateDocument={updateDocumentName}
                  onUpdateBundleTitle={updateBundleTitle}
                  onAssignToBundle={assignToBundle}
                  onRemoveFromBundle={removeFromBundle}
                  onUpdateQualityNotes={updateQualityNotes}
                  onUpdateCitationMetadata={updateCitationMetadata}
                />
              </div>
            )}
            {showArchived && archivedBundles.length === 0 && (
              <p className="mt-4 text-center text-xs text-slate-400 italic">No archived groups.</p>
            )}
          </section>

          {/* Column 3: standalone documents */}
          <aside className="min-w-0 space-y-2">
            <h2 className="mb-3 text-center text-sm font-semibold uppercase tracking-wider text-slate-400">Ungrouped</h2>
            {standaloneDocs.length === 0 ? (
              <p className="text-center text-xs text-slate-400 italic">
                {documents.length === 0 ? 'No documents yet.' : 'All documents are in a group.'}
              </p>
            ) : (
              <div className="space-y-1.5">
                {standaloneDocs.map(doc => (
                  <DocumentRow
                    key={doc.document_id}
                    doc={doc}
                    onDelete={remove}
                    onUpdate={updateDocumentName}
                    onUpdateQualityNotes={updateQualityNotes}
                    onUpdateCitationMetadata={updateCitationMetadata}
                    draggable={bundles.length > 0}
                  />
                ))}
              </div>
            )}
          </aside>

        </div>
      </main>

      {/* New version confirmation modal */}
      {supersedingBundle && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40">
          <div className="w-full max-w-sm rounded-2xl bg-white p-6 shadow-2xl">
            <h3 className="mb-1 text-base font-semibold text-slate-800">Create new version</h3>
            <p className="mb-4 text-sm text-slate-500">
              A new draft working group will be created. Once you promote it,{' '}
              <strong>{supersedingBundle.title}</strong> will be marked as archived and retained
              for 180 days before being automatically removed.
            </p>
            <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-slate-400">New group name</p>
            <input
              autoFocus
              value={newVersionTitle}
              onChange={e => setNewVersionTitle(e.target.value)}
              className="mb-4 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
            />
            <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-slate-400">Program</p>
            <select
              value={newVersionProgram}
              onChange={e => setNewVersionProgram(e.target.value as ProgramType)}
              className="mb-4 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-400 bg-white"
            >
              {(Object.entries(PROGRAM_LABELS) as [ProgramType, string][]).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </select>
            {supersedingBundle.documents.length > 0 && (
              <>
                <div className="mb-1 flex items-center justify-between">
                  <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">Carry over documents</p>
                  <div className="flex gap-2 text-[10px] text-slate-400">
                    <button
                      className="hover:text-slate-600"
                      onClick={() => setCarryOverDocs(Object.fromEntries(supersedingBundle.documents.map(d => [d.document_id, true])))}
                    >All</button>
                    <button
                      className="hover:text-slate-600"
                      onClick={() => setCarryOverDocs(Object.fromEntries(supersedingBundle.documents.map(d => [d.document_id, false])))}
                    >None</button>
                  </div>
                </div>
                <div className="mb-4 max-h-40 overflow-y-auto rounded-lg border border-slate-200 divide-y divide-slate-100">
                  {[...supersedingBundle.documents]
                    .sort((a, b) => {
                      const roleOrder: Record<string, number> = { master: 0, appendix: 1, supporting: 2 }
                      const ro = (roleOrder[a.bundle_role ?? ''] ?? 2) - (roleOrder[b.bundle_role ?? ''] ?? 2)
                      if (ro !== 0) return ro
                      return (a.role || a.filename).localeCompare(b.role || b.filename)
                    })
                    .map(entry => (
                    <label key={entry.document_id} className="flex cursor-pointer items-center gap-2.5 px-3 py-2 hover:bg-slate-50">
                      <input
                        type="checkbox"
                        checked={carryOverDocs[entry.document_id] ?? true}
                        onChange={e => setCarryOverDocs(prev => ({ ...prev, [entry.document_id]: e.target.checked }))}
                        className="h-3.5 w-3.5 shrink-0 accent-blue-600"
                      />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-xs text-slate-700">{entry.role || entry.filename}</span>
                        {entry.role && <span className="block truncate text-[10px] text-slate-400">{entry.filename}</span>}
                      </span>
                      {entry.bundle_role && (
                        <span className="shrink-0 rounded px-1 py-0.5 text-[9px] font-bold tracking-wide bg-slate-100 text-slate-500">{entry.bundle_role}</span>
                      )}
                    </label>
                  ))}
                </div>
              </>
            )}
            <div className="flex gap-2">
              <button
                disabled={!newVersionTitle.trim() || superseding}
                onClick={async () => {
                  const title = newVersionTitle.trim()
                  if (!title) return
                  setSuperseding(true)
                  try {
                    // Create as draft — old bundle stays live until the user clicks Promote.
                    const newBundle = await createBundle(title, newVersionProgram, true, supersedingBundle.bundle_id)
                    // Assign carried-over docs to the new bundle in parallel.
                    const toCarryOver = supersedingBundle.documents.filter(d => carryOverDocs[d.document_id] ?? true)
                    await Promise.all(toCarryOver.map(entry =>
                      assignToBundle(entry.document_id, {
                        bundle_id: newBundle.bundle_id,
                        bundle_role: entry.bundle_role,
                        role: entry.role,
                        description: entry.description,
                      })
                    ))
                    setSupersedingBundle(null)
                    await fetchBundles()
                  } finally {
                    setSuperseding(false)
                  }
                }}
                className="flex-1 rounded-lg bg-blue-600 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50 transition-colors"
              >
                {superseding ? 'Creating…' : 'Create new version'}
              </button>
              <button
                onClick={() => setSupersedingBundle(null)}
                className="flex-1 rounded-lg border border-slate-200 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

    </div>
  )
}
