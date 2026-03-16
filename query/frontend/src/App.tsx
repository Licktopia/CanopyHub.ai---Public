/**
 * Root component: wires shared state to either the desktop or mobile layout.
 *
 * Desktop (>=768px): three-pane resizable layout via react-resizable-panels —
 *   sidebar | conversation + query bar | optional PDF viewer.
 *
 * Mobile (<768px): single-column layout with a slide-out drawer for the
 *   sidebar and a full-screen overlay for the PDF viewer.
 *
 * The two layouts are completely separate component trees so neither can
 * accidentally affect the other's behaviour or styling.
 */
import { useEffect, useRef, useState } from 'react'
import type { QueryScope } from '@/types/api'
import { useConfig } from '@/context/ConfigContext'
import { Group, Panel, Separator, usePanelRef } from 'react-resizable-panels'
import { useDocuments } from '@/hooks/useDocuments'
import { useConversation } from '@/hooks/useConversation'
import { useAuth } from '@/hooks/useAuth'
import { useMediaQuery } from '@/hooks/useMediaQuery'
import { AuthProvider, useUser } from '@/context/AuthContext'
import { TutorialProvider } from '@/context/TutorialContext'
import { Sidebar } from '@/components/layout/Sidebar'
import { MainArea } from '@/components/layout/MainArea'
import { ConversationThread } from '@/components/conversation/ConversationThread'
import { QueryBar } from '@/components/query/QueryBar'
import { PdfViewer } from '@/components/pdf/PdfViewer'
import { PdfViewerProvider, usePdfViewer } from '@/context/PdfViewerContext'
import { useTutorial } from '@/context/TutorialContext'
import { TutorialOverlay } from '@/components/tutorial/TutorialOverlay'
import { TutorialWelcomeModal } from '@/components/tutorial/TutorialWelcomeModal'
import type { Message } from '@/hooks/useConversation'
import type { BundleRecord, DocumentRecord } from '@/types/api'

export default function App() {
  const { isLoading, logout } = useAuth()

  // Loading state while checking Cognito session
  if (isLoading) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#faf8f4]">
        <div className="text-center">
          <img src="/logo.png" alt="" className="mx-auto mb-4 h-16 w-16 object-contain mix-blend-multiply animate-pulse" />
          <p className="text-sm text-slate-400">Checking authentication...</p>
        </div>
      </div>
    )
  }

  // If we reach here, Cognito session is valid (useAuth redirects if not)
  return (
    <AuthProvider logout={logout}>
      <AuthenticatedApp />
    </AuthProvider>
  )
}

// --- Shared props passed to both layout components ---

interface LayoutProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoadingDocuments: boolean
  messages: Message[]
  isQuerying: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onSend: (
    query: string,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
  ) => void
  onStop: () => void
  onClear: () => void
  tutorial: ReturnType<typeof useTutorial>
  voiceInputEnabled: boolean
}

// --- Shared state ---

function AuthenticatedApp() {
  const { user, isLoadingProfile, markTutorialCompleted } = useUser()

  // Wait for profile fetch so TutorialProvider gets the real tutorial_completed
  // value instead of undefined (which falls through to localStorage).
  if (isLoadingProfile) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#faf8f4]">
        <div className="text-center">
          <img src="/logo.png" alt="" className="mx-auto mb-4 h-16 w-16 object-contain mix-blend-multiply animate-pulse" />
          <p className="text-sm text-slate-400">Loading profile...</p>
        </div>
      </div>
    )
  }

  return (
    <TutorialProvider
      onComplete={markTutorialCompleted}
      serverTutorialCompleted={user?.tutorial_completed}
    >
      <PdfViewerProvider>
        <AuthenticatedAppInner />
      </PdfViewerProvider>
    </TutorialProvider>
  )
}

function AuthenticatedAppInner() {
  const isMobile = useMediaQuery('(max-width: 768px)')
  const tutorial = useTutorial()

  const { documents, bundles, isLoading: isLoadingDocuments, fetchDocuments, fetchBundles } = useDocuments()
  const { messages, isQuerying, sendMessage, stopQuery, clearConversation } = useConversation()
  const { voiceInputEnabled } = useConfig()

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

  function handleScopeChange(newScope: QueryScope | null) {
    setScope(newScope)
    if (!newScope) return
    const isValidTutorialScope =
      newScope.type === 'bundle' ||
      (newScope.type === 'document' &&
        documents.find((d) => d.document_id === newScope.document_id)?.bundle_role === 'master')
    tutorial.notifyScopeSelected(newScope, !!isValidTutorialScope)
  }

  function handleSend(
    query: string,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
  ) {
    tutorial.notifyQuerySubmitted()
    sendMessage(query, documentId, bundleId, agentMode, documentIds, mentionedDocumentIds)
  }

  const layoutProps: LayoutProps = {
    documents,
    bundles,
    isLoadingDocuments,
    messages,
    isQuerying,
    scope,
    onScopeChange: handleScopeChange,
    onSend: handleSend,
    onStop: stopQuery,
    onClear: clearConversation,
    tutorial,
    voiceInputEnabled,
  }

  return (
    <>
      {isMobile ? <MobileLayout {...layoutProps} /> : <DesktopLayout {...layoutProps} />}
      <TutorialOverlay />
      {tutorial.showWelcomeModal && <TutorialWelcomeModal />}
    </>
  )
}

// --- Desktop layout (unchanged) ---

function DesktopLayout({
  documents,
  bundles,
  isLoadingDocuments,
  messages,
  isQuerying,
  scope,
  onScopeChange,
  onSend,
  onStop,
  onClear,
  tutorial,
  voiceInputEnabled,
}: LayoutProps) {
  const { viewerState } = usePdfViewer()
  const sidebarRef = usePanelRef()
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)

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

        {/* Sidebar panel */}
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
            onScopeChange={onScopeChange}
            onStartTutorial={tutorial.start}
          />
        </Panel>

        {/* Drag handle with collapse toggle */}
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

        {/* Main area panel */}
        <Panel minSize="300px" className="flex flex-col overflow-hidden">
          <MainArea
            messages={messages}
            documents={documents}
            bundles={bundles}
            isQuerying={isQuerying}
            scope={scope}
            onScopeChange={onScopeChange}
            onSend={onSend}
            onStop={onStop}
            onClear={onClear}
            voiceEnabled={voiceInputEnabled}
          />
        </Panel>

        {/* PDF viewer panel (shown when a citation is opened) */}
        {viewerState.isOpen && (
          <>
            <Separator className="group relative flex w-1.5 shrink-0 cursor-col-resize items-center justify-center bg-slate-200 transition-colors hover:bg-[#6B7A2A]" />
            <Panel defaultSize="40%" minSize="280px" className="flex flex-col">
              <PdfViewer />
            </Panel>
          </>
        )}

      </Group>
    </div>
  )
}

// --- Mobile layout ---

function MobileLayout({
  documents,
  bundles,
  isLoadingDocuments,
  messages,
  isQuerying,
  scope,
  onScopeChange,
  onSend,
  onStop,
  onClear,
  tutorial,
  voiceInputEnabled,
}: LayoutProps) {
  const { viewerState, closeViewer } = usePdfViewer()
  const [drawerOpen, setDrawerOpen] = useState(false)

  // Open the sidebar drawer automatically during tutorial steps that spotlight
  // sidebar content (steps 2–3). Close it at step 4 so the user can type.
  useEffect(() => {
    if (tutorial.step === 2 || tutorial.step === 3) {
      setDrawerOpen(true)
    } else if (tutorial.step === 4) {
      setDrawerOpen(false)
    }
  }, [tutorial.step])

  // Integrate the PDF overlay with browser history so the system back gesture
  // (Android edge swipe, browser back button) closes the viewer instead of
  // navigating away from the app and losing conversation state.
  useEffect(() => {
    if (!viewerState.isOpen) return
    history.pushState({ pdfOpen: true }, '')
    const handlePop = () => closeViewer()
    window.addEventListener('popstate', handlePop)
    return () => {
      window.removeEventListener('popstate', handlePop)
      // If the viewer was closed via the X button (not a back gesture), pop
      // the history entry we pushed so the browser stack stays clean.
      if (history.state?.pdfOpen) history.back()
    }
  }, [viewerState.isOpen, closeViewer])

  // Close the drawer automatically when the user picks a scope.
  function handleScopeChange(newScope: QueryScope | null) {
    onScopeChange(newScope)
    if (newScope) setDrawerOpen(false)
  }

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-slate-50">

      {/* Top navigation bar */}
      <div className="flex shrink-0 items-center gap-3 border-b border-slate-200 bg-white px-4 py-3">
        <button
          onClick={() => setDrawerOpen(true)}
          className="flex h-9 w-9 items-center justify-center rounded-lg text-slate-500 hover:bg-slate-100 active:bg-slate-200"
          aria-label="Open document library"
        >
          <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M4 12h16M4 18h16" />
          </svg>
        </button>
        <img src="/logo.png" alt="" className="h-7 w-7 object-contain mix-blend-multiply" />
        <h1 className="font-lora text-lg font-bold leading-none">
          <span className="text-[#6B7A2A]">SIP</span>
          <span className="text-[#3D1C02]"> Squirrel</span>
        </h1>
      </div>

      {/* Conversation (fills remaining space) */}
      <div className="min-h-0 flex-1 overflow-hidden">
        <ConversationThread messages={messages} onClear={onClear} />
      </div>

      {/* Query bar — expanded during tutorial step 4 so the typed query is visible */}
      <div className={`shrink-0 ${tutorial.step === 4 ? 'h-[55vh]' : 'h-44'}`}>
        <QueryBar
          documents={documents}
          bundles={bundles}
          scope={scope}
          onScopeChange={handleScopeChange}
          onSend={onSend}
          onStop={onStop}
          isQuerying={isQuerying}
          voiceEnabled={voiceInputEnabled}
          mobile
        />
      </div>

      {/* Drawer backdrop */}
      <div
        className={`fixed inset-0 z-40 bg-black/40 transition-opacity duration-300 ${
          drawerOpen ? 'opacity-100' : 'pointer-events-none opacity-0'
        }`}
        onClick={() => setDrawerOpen(false)}
      />

      {/* Sidebar drawer */}
      <div
        className={`fixed inset-y-0 left-0 z-50 flex w-[min(320px,90vw)] flex-col bg-[#faf8f4] shadow-xl transition-transform duration-300 ${
          drawerOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <Sidebar
          documents={documents}
          bundles={bundles}
          isLoadingDocuments={isLoadingDocuments}
          scope={scope}
          onScopeChange={handleScopeChange}
          onStartTutorial={tutorial.start}
          onClose={() => setDrawerOpen(false)}
        />
      </div>

      {/* PDF viewer (full-screen overlay) */}
      {/* Closed by the X button or the system back gesture (handled via History API above). */}
      {viewerState.isOpen && (
        <div className="fixed inset-0 z-50 flex flex-col bg-white">
          <PdfViewer />
        </div>
      )}

    </div>
  )
}
