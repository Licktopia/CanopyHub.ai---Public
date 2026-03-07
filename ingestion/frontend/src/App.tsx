/**
 * Root component for the Document Manager app.
 *
 * Full-page layout:
 *   - Header: app title + "Open Research Assistant" link to query app
 *   - Upload zone (drag-and-drop) with live ingestion progress
 *   - Manage Bundles button → modal
 *   - Document list with full CRUD: delete documents, manage bundles
 */
import { useEffect, useState } from 'react'
import { useDocuments } from '@/hooks/useDocuments'
import { useAuth } from '@/hooks/useAuth'
import { DocumentUpload } from '@/components/DocumentUpload'
import { DocumentList } from '@/components/DocumentList'
import { BundleManager } from '@/components/BundleManager'
import { LoginPage } from '@/components/LoginPage'

export default function App() {
  const { isAuthenticated, login, error: authError, isLoading: authLoading } = useAuth()
  if (!isAuthenticated) return <LoginPage login={login} error={authError} isLoading={authLoading} />
  return <AuthenticatedApp />
}

function AuthenticatedApp() {
  const {
    documents,
    bundles,
    isLoading,
    isUploading,
    isFileSending,
    ingestionJob,
    uploadError,
    fetchDocuments,
    fetchBundles,
    upload,
    remove,
    createBundle,
    removeBundle,
    updateDocumentName,
    updateBundleTitle,
    assignToBundle,
    removeFromBundle,
  } = useDocuments()

  const [showBundleManager, setShowBundleManager] = useState(false)

  useEffect(() => {
    void Promise.all([fetchDocuments(), fetchBundles()])
  }, [fetchDocuments, fetchBundles])

  return (
    <div className="min-h-screen bg-slate-50">
      {/* Header */}
      <header className="border-b border-slate-200 bg-white px-6 py-4">
        <div className="mx-auto flex max-w-3xl items-center gap-4">
          <div className="flex items-center gap-3">
            <div>
              <h1 className="text-xl font-extrabold leading-tight tracking-tight">
                <span className="text-[#6B7A2A]">SIP</span>
                <span className="text-[#3D1C02]"> Squirrel</span>
                <span className="ml-2 text-base font-semibold text-slate-400">— Document Manager</span>
              </h1>
              <p className="text-[10px] font-semibold text-[#8B6347] tracking-widest uppercase mt-0.5">
                Environmental Law Research Assistant
              </p>
            </div>
          </div>

          <div className="ml-auto flex items-center gap-3">
            <a
              href="https://legal-document-analyzer-olive.vercel.app"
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

      {/* Main content */}
      <main className="mx-auto max-w-3xl px-6 py-8 space-y-6">

        {/* Upload section */}
        <section>
          <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-slate-400">Upload</h2>
          <DocumentUpload onUpload={upload} ingestionJob={ingestionJob} isFileSending={isFileSending} />

          {/* Upload error */}
          {uploadError && (
            <div className="mt-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
              <strong>Upload failed:</strong> {uploadError}
            </div>
          )}
        </section>

        {/* Documents section */}
        <section>
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
              Documents ({documents.length})
            </h2>
            <button
              onClick={() => setShowBundleManager(true)}
              className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 hover:border-amber-300 hover:bg-amber-50 hover:text-amber-700 transition-colors"
            >
              <svg className="h-3.5 w-3.5 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
              </svg>
              Manage Bundles
              {bundles.length > 0 && (
                <span className="rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700">
                  {bundles.length}
                </span>
              )}
            </button>
          </div>

          {isUploading && (
            <div className="mb-3 flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-700">
              <div className="h-3 w-3 animate-spin rounded-full border-2 border-amber-400 border-t-transparent" />
              Ingestion in progress — document will appear in the list when complete.
            </div>
          )}

          <DocumentList
            documents={documents}
            bundles={bundles}
            isLoading={isLoading}
            onDelete={remove}
            onDeleteBundle={removeBundle}
            onUpdateDocument={updateDocumentName}
            onUpdateBundleTitle={updateBundleTitle}
            onRemoveFromBundle={removeFromBundle}
          />
        </section>
      </main>

      {/* Bundle Manager modal */}
      {showBundleManager && (
        <BundleManager
          documents={documents}
          bundles={bundles}
          onClose={() => setShowBundleManager(false)}
          onCreateBundle={createBundle}
          onAssignToBundle={assignToBundle}
        />
      )}
    </div>
  )
}
