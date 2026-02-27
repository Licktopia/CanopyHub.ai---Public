/**
 * Root component: wires state hooks to the resizable two-panel layout.
 *
 * Uses react-resizable-panels v4 (exports: Group, Panel, Separator, usePanelRef).
 * The sidebar Panel is collapsible; the resize handle shows a collapse toggle on hover.
 */
import { useEffect, useState } from 'react'
import type { QueryScope } from '@/types/api'
import { Group, Panel, Separator, usePanelRef } from 'react-resizable-panels'
import { useDocuments } from '@/hooks/useDocuments'
import { useConversation } from '@/hooks/useConversation'
import { useTemplates } from '@/hooks/useTemplates'
import { Sidebar } from '@/components/layout/Sidebar'
import { MainArea } from '@/components/layout/MainArea'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { usePdfViewer } from '@/context/PdfViewerContext'

export default function App() {
  const { viewerState } = usePdfViewer()

  const {
    documents,
    bundles,
    isLoading: isLoadingDocuments,
    isUploading,
    ingestionJob,
    uploadError,
    fetchDocuments,
    fetchBundles,
    upload,
    remove,
    createBundle,
    removeBundle,
    assignToBundle,
    removeFromBundle,
  } = useDocuments()

  const { messages, isQuerying, sendMessage, stopQuery, clearConversation } = useConversation()
  const { templates } = useTemplates()

  const sidebarRef = usePanelRef()
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [scope, setScope] = useState<QueryScope | null>(null)

  useEffect(() => {
    void Promise.all([fetchDocuments(), fetchBundles()])
  }, [fetchDocuments, fetchBundles])

  function toggleSidebar() {
    const panel = sidebarRef.current
    if (!panel) return
    if (panel.isCollapsed()) {
      panel.expand()
      setSidebarCollapsed(false)
    } else {
      panel.collapse()
      setSidebarCollapsed(true)
    }
  }

  return (
    <div className="h-screen overflow-hidden bg-slate-50">
      <Group orientation="horizontal" className="h-full">

        {/* ── Sidebar panel ─────────────────────────────────────── */}
        <Panel
          panelRef={sidebarRef}
          defaultSize="20%"
          minSize="180px"
          collapsible
          collapsedSize="0%"
          className="flex flex-col bg-white"
        >
          <Sidebar
            documents={documents}
            bundles={bundles}
            isLoadingDocuments={isLoadingDocuments}
            ingestionJob={ingestionJob}
            templates={templates}
            onUpload={upload}
            onDelete={remove}
            onNewConversation={clearConversation}
            onCreateBundle={createBundle}
            onDeleteBundle={removeBundle}
            onAssignToBundle={assignToBundle}
            onRemoveFromBundle={removeFromBundle}
            isQuerying={isQuerying}
            scope={scope}
            onScopeChange={setScope}
          />
        </Panel>

        {/* ── Drag handle with collapse toggle ──────────────────── */}
        <Separator className="group relative flex w-1.5 shrink-0 cursor-col-resize items-center justify-center bg-slate-200 transition-colors hover:bg-blue-400">
          <button
            onClick={toggleSidebar}
            title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            className="absolute z-10 flex h-6 w-6 items-center justify-center rounded-full border border-slate-300 bg-white shadow-sm opacity-0 transition-opacity group-hover:opacity-100 hover:border-blue-400 hover:text-blue-600"
          >
            <svg
              className={`h-3 w-3 transition-transform ${sidebarCollapsed ? 'rotate-180' : ''}`}
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
            >
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
            </svg>
          </button>
        </Separator>

        {/* ── Main area panel ───────────────────────────────────── */}
        <Panel minSize="300px" className="flex flex-col">
          <MainArea
            messages={messages}
            documents={documents}
            bundles={bundles}
            templates={templates}
            isQuerying={isQuerying}
            isIngesting={isUploading}
            scope={scope}
            onScopeChange={setScope}
            onSend={sendMessage}
            onStop={stopQuery}
            onClear={clearConversation}
          />
        </Panel>

        {/* ── PDF viewer panel (shown when a citation is opened) ─ */}
        {viewerState.isOpen && (
          <>
            <Separator className="group relative flex w-1.5 shrink-0 cursor-col-resize items-center justify-center bg-slate-200 transition-colors hover:bg-blue-400" />
            <Panel defaultSize="40%" minSize="280px" className="flex flex-col">
              <PdfViewer />
            </Panel>
          </>
        )}

      </Group>

      {/* Upload error toast */}
      {uploadError && (
        <div className="fixed bottom-4 right-4 max-w-sm rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 shadow-lg">
          <strong>Upload failed:</strong> {uploadError}
        </div>
      )}
    </div>
  )
}
