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
import { LANDING_URL } from '@/auth/cognitoConfig'
import type { ProgramType } from '@/types/api'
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

function DocumentManagerApp({ logout, userEmail }: { logout: () => void; userEmail: string | null }) {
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
    remove,
    createBundle,
    removeBundle,
    updateDocumentName,
    updateBundleTitle,
    assignToBundle,
    removeFromBundle,
    updateQualityNotes,
  } = useDocuments()

  const [creatingBundle, setCreatingBundle] = useState(false)
  const [newBundleTitle, setNewBundleTitle] = useState('')
  const [newBundleProgram, setNewBundleProgram] = useState<ProgramType>('regional_haze')
  const [searchText, setSearchText] = useState('')

  // Search filters on group name — bundles filter first, docs follow their group.
  const filteredBundles = useMemo(() => {
    if (!searchText.trim()) return bundles
    const q = searchText.toLowerCase()
    return bundles.filter(b => b.title.toLowerCase().includes(q))
  }, [bundles, searchText])

  const filteredBundleIds = useMemo(
    () => new Set(filteredBundles.map(b => b.bundle_id)),
    [filteredBundles],
  )

  const filteredDocs = useMemo(
    () => documents.filter(d => !d.bundle_id || filteredBundleIds.has(d.bundle_id)),
    [documents, filteredBundleIds],
  )

  const standaloneDocs = useMemo(
    () => documents.filter(d => !d.bundle_id),
    [documents],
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
            <div>
              <h1 className="text-xl font-extrabold leading-tight tracking-tight">
                <span className="text-[#6B7A2A]">SIP</span>
                <span className="text-[#3D1C02]"> Squirrel</span>
                <span className="ml-2 text-base font-semibold text-slate-400">— Document Manager</span>
              </h1>
              <p className="text-[10px] font-semibold text-[#8B6347] tracking-widest uppercase mt-0.5">
                Regulatory Document Research Assistant
              </p>
            </div>
          </div>

          <div className="ml-auto flex items-center gap-3">
            {userEmail && (
              <span className="text-xs text-slate-400">{userEmail}</span>
            )}
            <button
              onClick={logout}
              className="text-xs text-slate-400 hover:text-slate-600 transition-colors"
            >
              Sign out
            </button>
            <a
              href="https://sipsquirrel.canopyhub.ai"
              target="_blank"
              rel="noreferrer"
              className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-sm font-medium text-slate-600 hover:border-blue-300 hover:bg-blue-50 hover:text-blue-700 transition-colors"
            >
              Open Research Assistant
              <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" />
              </svg>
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
              activeJobCount={activeJobCount}
            />
          </aside>

          {/* Column 2: document groups */}
          <section className="min-w-0">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
                Document Groups ({bundles.length})
              </h2>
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
                  New Document Group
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
            />
          </section>

          {/* Column 3: standalone documents */}
          <aside className="min-w-0 space-y-2">
            <h2 className="mb-3 text-center text-sm font-semibold uppercase tracking-wider text-slate-400">Standalone</h2>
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
                    draggable={bundles.length > 0}
                  />
                ))}
              </div>
            )}
          </aside>

        </div>
      </main>

    </div>
  )
}
