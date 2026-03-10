/**
 * Root component: wires state hooks to the resizable two-panel layout.
 *
 * Uses react-resizable-panels v4 (exports: Group, Panel, Separator, usePanelRef).
 * The sidebar Panel is collapsible; the resize handle shows a collapse toggle on hover.
 */
import { useEffect, useRef, useState } from 'react'
import type { QueryScope } from '@/types/api'
import { Group, Panel, Separator, usePanelRef } from 'react-resizable-panels'
import { useDocuments } from '@/hooks/useDocuments'
import { useConversation } from '@/hooks/useConversation'
import { useAuth } from '@/hooks/useAuth'
import { Sidebar } from '@/components/layout/Sidebar'
import { MainArea } from '@/components/layout/MainArea'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { LoginPage } from '@/components/LoginPage'
import { usePdfViewer } from '@/context/PdfViewerContext'
import { useTutorial } from '@/context/TutorialContext'
import { TutorialOverlay } from '@/components/tutorial/TutorialOverlay'
import { TutorialWelcomeModal } from '@/components/tutorial/TutorialWelcomeModal'

export default function App() {
  const { isAuthenticated, login, error: authError, isLoading: authLoading } = useAuth()
  if (!isAuthenticated) return <LoginPage login={login} error={authError} isLoading={authLoading} />
  return <AuthenticatedApp />
}

function AuthenticatedApp() {
  const { viewerState } = usePdfViewer()
  const tutorial = useTutorial()

  const { documents, bundles, isLoading: isLoadingDocuments, fetchDocuments, fetchBundles } = useDocuments()
  const { messages, isQuerying, sendMessage, stopQuery, clearConversation } = useConversation()

  const sidebarRef = usePanelRef()
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [scope, setScope] = useState<QueryScope | null>(null)

  // Track isQuerying transitions to fire notifyAnswerComplete when streaming ends.
  const prevIsQueryingRef = useRef(isQuerying)
  useEffect(() => {
    if (prevIsQueryingRef.current && !isQuerying) {
      tutorial.notifyAnswerComplete()
    }
    prevIsQueryingRef.current = isQuerying
  }, [isQuerying]) // eslint-disable-line react-hooks/exhaustive-deps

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

  function handleScopeChange(newScope: QueryScope | null) {
    setScope(newScope)
    if (!newScope) return
    // Step 3 gate: only advance if the user selected the bundle itself or its master document.
    const isValidTutorialScope =
      newScope.type === 'bundle' ||
      (newScope.type === 'document' &&
        documents.find((d) => d.document_id === newScope.document_id)?.bundle_role === 'master')
    tutorial.notifyScopeSelected(newScope, !!isValidTutorialScope)
  }

  function handleSend(
    query: string,
    templateKey?: string,
    templateParams?: Record<string, string>,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
  ) {
    tutorial.notifyQuerySubmitted()
    sendMessage(query, templateKey, templateParams, documentId, bundleId, agentMode, documentIds, mentionedDocumentIds)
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
          className="flex flex-col bg-[#faf8f4]"
        >
          <Sidebar
            documents={documents}
            bundles={bundles}
            isLoadingDocuments={isLoadingDocuments}
            scope={scope}
            onScopeChange={handleScopeChange}
            onStartTutorial={tutorial.start}
          />
        </Panel>

        {/* ── Drag handle with collapse toggle ──────────────────── */}
        <Separator className="group relative flex w-1.5 shrink-0 cursor-col-resize items-center justify-center bg-slate-200 transition-colors hover:bg-[#6B7A2A]">
          <button
            onClick={toggleSidebar}
            title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            className="absolute z-10 flex h-6 w-6 items-center justify-center rounded-full border border-slate-300 bg-white shadow-sm opacity-0 transition-opacity group-hover:opacity-100 hover:border-[#6B7A2A] hover:text-[#6B7A2A]"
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
        <Panel minSize="300px" className="flex flex-col overflow-hidden">
          <MainArea
            messages={messages}
            documents={documents}
            bundles={bundles}
            isQuerying={isQuerying}
            scope={scope}
            onScopeChange={setScope}
            onSend={handleSend}
            onStop={stopQuery}
            onClear={clearConversation}
          />
        </Panel>

        {/* ── PDF viewer panel (shown when a citation is opened) ─ */}
        {viewerState.isOpen && (
          <>
            <Separator className="group relative flex w-1.5 shrink-0 cursor-col-resize items-center justify-center bg-slate-200 transition-colors hover:bg-[#6B7A2A]" />
            <Panel defaultSize="40%" minSize="280px" className="flex flex-col">
              <PdfViewer />
            </Panel>
          </>
        )}

      </Group>

      {/* Tutorial UI — rendered above everything else */}
      <TutorialOverlay />
      {tutorial.showWelcomeModal && <TutorialWelcomeModal />}
    </div>
  )
}
