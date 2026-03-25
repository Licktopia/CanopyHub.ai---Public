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
import { useEffect, useMemo, useRef, useState } from 'react'
import type { BundleRecord, DocumentRecord, QueryScope, ConversationSummary } from '@/types/api'
import { getBundle } from '@/api/documents'
import { useConfig } from '@/context/ConfigContext'
import { Group, Panel, Separator, usePanelRef } from 'react-resizable-panels'
import { useDocuments } from '@/hooks/useDocuments'
import { useConversation } from '@/hooks/useConversation'
import { useConversations } from '@/hooks/useConversations'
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
import { getConversation, patchConversationScope } from '@/api/conversations'
import { ConversationLimitModal } from '@/components/conversation/ConversationLimitModal'
import { ResearchGuide } from '@/components/guide/ResearchGuide'

export default function App() {
  const { isLoading, logout } = useAuth()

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
  onNew: () => void
  conversationTitle: string | null
  bundleTitle: string | null
  /** ISO-8601 UTC. Set when the active conversation's bundle expires soon. */
  bundleExpiresAt: string | null
  /** bundle_id of the active conversation, or null if the bundle was deleted. */
  activeConversationBundleId: string | null
  // Conversations sidebar
  conversations: ConversationSummary[]
  activeConversationId: string | null
  conversationsLoading: boolean
  conversationTotal: number
  conversationLimit: number
  onSelectConversation: (id: string) => void
  onDeleteConversation: (id: string) => void
  onRenameConversation: (id: string, title: string) => void
  onImported: () => void
  pendingNew: boolean
  tutorial: ReturnType<typeof useTutorial>
  voiceInputEnabled: boolean
  hasWorkingGroup: boolean
  onWorkingGroupChange: (bundleId: string | null) => void
  /** Archived bundle fetched on-demand when the active conversation references it. */
  activeArchivedBundle: BundleRecord | null
  /** Controlled sidebar tab — switches to 'chats' automatically when a query is sent. */
  sidebarTab: 'chats' | 'documents'
  onSidebarTabChange: (tab: 'chats' | 'documents') => void
  onOpenGuide: () => void
  onContinueResearching: (messageId: string) => void
  onDismissContinuation: (messageId: string) => void
  onSynthesizeNow: (messageId: string) => void
  onContinueFromChoice: (messageId: string) => void
}

// --- Shared state ---

function AuthenticatedApp() {
  const { user, isLoadingProfile, markTutorialCompleted } = useUser()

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
  const {
    messages,
    conversationId,
    isQuerying,
    refreshTrigger,
    limitReached,
    dismissLimitReached,
    sendMessage,
    stopQuery,
    loadConversation,
    newConversation,
    continueResearching,
    dismissContinuation,
    synthesizeNow,
    continueFromChoice,
  } = useConversation()
  const {
    conversations,
    total: conversationTotal,
    limit: conversationLimit,
    isLoading: conversationsLoading,
    fetchConversations,
    deleteConversation,
    renameConversation,
  } = useConversations()
  const { voiceInputEnabled } = useConfig()

  const [scope, setScope] = useState<QueryScope | null>(() => {
    try {
      const stored = sessionStorage.getItem('sip-scope')
      return stored ? (JSON.parse(stored) as QueryScope) : null
    } catch {
      return null
    }
  })
  const [activeArchivedBundle, setActiveArchivedBundle] = useState<BundleRecord | null>(null)
  const [hasWorkingGroup, setHasWorkingGroup] = useState(false)
  const [pendingNew, setPendingNew] = useState(false)
  const [sidebarTab, setSidebarTab] = useState<'chats' | 'documents'>('documents')
  const [showResearchGuide, setShowResearchGuide] = useState(false)

  // Only hide the placeholder once the new conversation actually appears in the list.
  // This prevents the stub from disappearing during streaming (before fetchConversations runs).
  useEffect(() => {
    if (conversationId !== null && conversations.some((c) => c.conversation_id === conversationId)) {
      setPendingNew(false)
    }
  }, [conversationId, conversations])

  // When a conversation referencing an archived bundle is active, merge that bundle
  // into the working set so its documents appear in DocumentLibrary. The archived
  // bundle is intentionally excluded from WorkingGroupPicker (Sidebar receives only
  // the active `bundles` list), but DocumentLibrary needs the merged set to render
  // the document checkboxes correctly when navigating to the Documents tab.
  const effectiveBundles = useMemo(() => {
    if (
      activeArchivedBundle &&
      !bundles.some((b) => b.bundle_id === activeArchivedBundle.bundle_id)
    ) {
      return [...bundles, activeArchivedBundle]
    }
    return bundles
  }, [bundles, activeArchivedBundle])

  // Build a map from document_id → bundle context from active + archived bundles.
  // Used to: (1) filter bundled documents, (2) look up bundle_id/role by doc_id.
  const docBundleMap = useMemo(() => {
    const map = new Map<string, { bundle_id: string; bundle_role: string }>()
    for (const bundle of effectiveBundles) {
      for (const entry of bundle.documents) {
        if (!map.has(entry.document_id)) {
          map.set(entry.document_id, { bundle_id: bundle.bundle_id, bundle_role: entry.bundle_role })
        }
      }
    }
    return map
  }, [effectiveBundles])

  // Filter out standalone documents (no bundle) — they are not scopeable in the query app.
  const bundledDocuments = useMemo(
    () => documents.filter((d) => docBundleMap.has(d.document_id)),
    [documents, docBundleMap],
  )

  // Derive display titles from the active conversation + bundles list.
  const activeConv = conversations.find((c) => c.conversation_id === conversationId)
  const conversationTitle = activeConv?.title ?? null
  const bundleTitle = activeConv?.bundle_title ?? null
  const bundleExpiresAt = activeConv?.bundle_expires_at ?? null
  const activeConversationBundleId = activeConv?.bundle_id ?? null

  // Persist scope to sessionStorage so it survives a page reload. Without this,
  // messages restored from sessionStorage would trigger the read-only banner
  // before the user has a chance to reselect or reload their conversation.
  useEffect(() => {
    if (scope === null) {
      sessionStorage.removeItem('sip-scope')
    } else {
      sessionStorage.setItem('sip-scope', JSON.stringify(scope))
    }
  }, [scope])

  // Load data on mount.
  useEffect(() => {
    void Promise.all([fetchDocuments(), fetchBundles(), fetchConversations()])
  }, [fetchDocuments, fetchBundles, fetchConversations])

  // Refresh conversations whenever a turn is saved (refreshTrigger increments).
  useEffect(() => {
    if (refreshTrigger > 0) void fetchConversations()
  }, [refreshTrigger, fetchConversations])

  // Track isQuerying transitions to fire notifyAnswerComplete when streaming ends.
  const prevIsQueryingRef = useRef(isQuerying)
  useEffect(() => {
    if (prevIsQueryingRef.current && !isQuerying) {
      tutorial.notifyAnswerComplete()
    }
    prevIsQueryingRef.current = isQuerying
  }, [isQuerying]) // eslint-disable-line react-hooks/exhaustive-deps

  function handleWorkingGroupChange(bundleId: string | null) {
    setHasWorkingGroup(bundleId !== null)
  }

  function handleScopeChange(newScope: QueryScope | null) {
    // Extract bundle_id from a scope (or null for 'all'/null scopes).
    function scopeBundleId(s: QueryScope | null): string | null {
      if (!s) return null
      if (s.type === 'bundle' || s.type === 'document' || s.type === 'documents') return s.bundle_id
      return null
    }

    const newBundleId = scopeBundleId(newScope)
    const currentBundleId = scopeBundleId(scope)

    // If the user switches to a different bundle while a conversation has messages,
    // start fresh so conversations stay scoped to a single document group.
    if (newScope && messages.length > 0 && newBundleId !== currentBundleId) {
      newConversation()
    }

    setScope(newScope)

    // Rule 3: keep document_ids in sync in the DB whenever scope changes mid-conversation.
    // Only fires if a conversation is already active (conversationId set) and we're staying
    // within the same bundle (cross-bundle transitions start a new conversation above).
    if (conversationId && newBundleId === currentBundleId) {
      const docIds = newScope?.type === 'document' ? [newScope.document_id]
        : newScope?.type === 'documents' ? newScope.document_ids
        : null  // bundle or null scope = full bundle, clear document_ids
      void patchConversationScope(conversationId, docIds)
    }

    if (!newScope) return
    const isValidTutorialScope =
      newScope.type === 'bundle' ||
      (newScope.type === 'document' &&
        docBundleMap.get(newScope.document_id)?.bundle_role === 'master')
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
    // For document-scoped queries, pass the bundle_id carried by the scope so
    // the conversation always records which bundle it belongs to (rule 1:
    // bundle_id is always stored on the conversation after the first message).
    const parentBundleId = bundleId ? null
      : (scope?.type === 'document' || scope?.type === 'documents') ? scope.bundle_id
      : null
    setSidebarTab('chats')
    tutorial.notifyQuerySubmitted()
    sendMessage(query, documentId, bundleId, agentMode, documentIds, mentionedDocumentIds, parentBundleId)
  }

  async function handleSelectConversation(id: string) {
    setPendingNew(false)
    setActiveArchivedBundle(null)
    try {
      const detail = await getConversation(id)
      loadConversation(detail)
      // Restore the exact scope that was active when the conversation was started.
      // bundle_id is always present on document/documents scopes (stored via parent_bundle_id).
      if (detail.document_ids && detail.document_ids.length > 1 && detail.bundle_id) {
        setScope({ type: 'documents', document_ids: detail.document_ids, bundle_id: detail.bundle_id })
      } else if (detail.document_ids && detail.document_ids.length === 1 && detail.bundle_id) {
        setScope({ type: 'document', document_id: detail.document_ids[0], bundle_id: detail.bundle_id })
      } else if (detail.bundle_id) {
        setScope({ type: 'bundle', bundle_id: detail.bundle_id })
      } else {
        setScope(null)
      }
      // If the conversation's bundle was superseded, fetch it so the thread
      // can show the "older document set" banner. Applies to all scope types —
      // document-scoped conversations still belong to a bundle that may be archived.
      if (detail.bundle_superseded_at && detail.bundle_id) {
        getBundle(detail.bundle_id).then(b => {
          if (b) setActiveArchivedBundle(b)
        })
      }
    } catch {
      // If load fails, just ignore — don't break the UI.
    }
  }

  function handleNewConversation() {
    newConversation()
    setPendingNew(true)
    // If the current scope is on an archived bundle, clear it — the user should
    // pick an active bundle for the new conversation.
    if (activeArchivedBundle) {
      setActiveArchivedBundle(null)
      setScope(null)
    }
    // Otherwise keep scope — user likely wants to continue querying the same active bundle.
  }

  async function handleDeleteConversation(id: string) {
    await deleteConversation(id)
    // If we deleted the active conversation, reset to empty state.
    if (id === conversationId) {
      newConversation()
    }
  }

  const layoutProps: LayoutProps = {
    documents: bundledDocuments,
    bundles,
    isLoadingDocuments,
    messages,
    isQuerying,
    scope,
    onScopeChange: handleScopeChange,
    onSend: handleSend,
    onStop: stopQuery,
    onNew: handleNewConversation,
    conversationTitle,
    bundleTitle,
    bundleExpiresAt,
    activeConversationBundleId,
    conversations,
    activeConversationId: pendingNew ? '__new__' : conversationId,
    conversationsLoading,
    conversationTotal,
    conversationLimit,
    onSelectConversation: handleSelectConversation,
    onDeleteConversation: handleDeleteConversation,
    onRenameConversation: renameConversation,
    onImported: () => void fetchConversations(),
    pendingNew,
    tutorial,
    voiceInputEnabled,
    hasWorkingGroup,
    onWorkingGroupChange: handleWorkingGroupChange,
    activeArchivedBundle,
    sidebarTab,
    onSidebarTabChange: setSidebarTab,
    onOpenGuide: () => setShowResearchGuide(true),
    onContinueResearching: continueResearching,
    onDismissContinuation: dismissContinuation,
    onSynthesizeNow: synthesizeNow,
    onContinueFromChoice: continueFromChoice,
  }

  return (
    <>
      {isMobile ? <MobileLayout {...layoutProps} /> : <DesktopLayout {...layoutProps} />}
      <TutorialOverlay onOpenGuide={() => setShowResearchGuide(true)} />
      {tutorial.showWelcomeModal && <TutorialWelcomeModal />}
      {limitReached && (
        <ConversationLimitModal
          limit={conversationLimit}
          onDismiss={dismissLimitReached}
        />
      )}
      {showResearchGuide && (
        <ResearchGuide onClose={() => setShowResearchGuide(false)} />
      )}
    </>
  )
}

// --- Desktop layout ---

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
  onNew,
  conversationTitle,
  bundleTitle,
  bundleExpiresAt,
  activeConversationBundleId,
  conversations,
  activeConversationId,
  conversationsLoading,
  conversationTotal,
  conversationLimit,
  onSelectConversation,
  onDeleteConversation,
  onRenameConversation,
  onImported,
  pendingNew,
  tutorial,
  voiceInputEnabled,
  hasWorkingGroup,
  onWorkingGroupChange,
  activeArchivedBundle,
  sidebarTab,
  onSidebarTabChange,
  onOpenGuide,
  onContinueResearching,
  onDismissContinuation,
  onSynthesizeNow,
  onContinueFromChoice,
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
            onOpenGuide={onOpenGuide}
            conversations={conversations}
            activeConversationId={activeConversationId}
            conversationsLoading={conversationsLoading}
            conversationTotal={conversationTotal}
            conversationLimit={conversationLimit}
            onSelectConversation={onSelectConversation}
            onNewConversation={onNew}
            onDeleteConversation={onDeleteConversation}
            onRenameConversation={onRenameConversation}
            onImported={onImported}
            pendingNew={pendingNew}
            tutorialStep={tutorial.step}
            onWorkingGroupChange={onWorkingGroupChange}
            activeArchivedBundle={activeArchivedBundle}
            activeTab={sidebarTab}
            onActiveTabChange={onSidebarTabChange}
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
            onNew={onNew}
            conversationTitle={conversationTitle}
            bundleTitle={bundleTitle}
            bundleExpiresAt={bundleExpiresAt}
            activeConversationBundleId={activeConversationBundleId}
            activeArchivedBundle={activeArchivedBundle}
            voiceEnabled={voiceInputEnabled}
            hasWorkingGroup={hasWorkingGroup}
            onContinueResearching={onContinueResearching}
            onDismissContinuation={onDismissContinuation}
            onSynthesizeNow={onSynthesizeNow}
            onContinueFromChoice={onContinueFromChoice}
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
  onNew,
  conversationTitle,
  bundleTitle,
  bundleExpiresAt,
  activeConversationBundleId,
  conversations,
  activeConversationId,
  conversationsLoading,
  conversationTotal,
  conversationLimit,
  onSelectConversation,
  onDeleteConversation,
  onRenameConversation,
  onImported,
  pendingNew,
  tutorial,
  voiceInputEnabled,
  hasWorkingGroup,
  onWorkingGroupChange,
  activeArchivedBundle,
  sidebarTab,
  onSidebarTabChange,
  onOpenGuide,
  onContinueResearching,
  onDismissContinuation,
  onSynthesizeNow,
  onContinueFromChoice,
}: LayoutProps) {
  const { viewerState, closeViewer } = usePdfViewer()
  const [drawerOpen, setDrawerOpen] = useState(false)

  useEffect(() => {
    if (tutorial.step === 2 || tutorial.step === 3) {
      setDrawerOpen(true)
    } else if (tutorial.step === 4) {
      setDrawerOpen(false)
    }
  }, [tutorial.step])

  useEffect(() => {
    if (!viewerState.isOpen) return
    history.pushState({ pdfOpen: true }, '')
    const handlePop = () => closeViewer()
    window.addEventListener('popstate', handlePop)
    return () => {
      window.removeEventListener('popstate', handlePop)
      if (history.state?.pdfOpen) history.back()
    }
  }, [viewerState.isOpen, closeViewer])

  function handleScopeChange(newScope: QueryScope | null) {
    onScopeChange(newScope)
  }

  function handleSelectConversation(id: string) {
    onSelectConversation(id)
    setDrawerOpen(false)
  }

  function handleNewConversation() {
    onNew()
    setDrawerOpen(false)
  }

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-slate-50">

      {/* Top navigation bar */}
      <div className="flex shrink-0 items-center gap-3 border-b border-slate-200 bg-white px-4 py-3">
        <button
          onClick={() => setDrawerOpen(true)}
          className="flex h-9 w-9 items-center justify-center rounded-lg text-slate-500 hover:bg-slate-100 active:bg-slate-200"
          aria-label="Open sidebar"
        >
          <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 6h16M4 12h16M4 18h16" />
          </svg>
        </button>
        <img src="/logo.png" alt="" className="h-7 w-7 object-contain mix-blend-multiply" />
        <div className="min-w-0 flex-1">
          <h1 className="font-lora text-lg font-bold leading-none">
            <span className="text-[#6B7A2A]">SIP</span>
            <span className="text-[#3D1C02]"> Squirrel</span>
          </h1>
          {conversationTitle && (
            <p className="truncate text-xs text-slate-400 leading-tight">{conversationTitle}</p>
          )}
        </div>
        <button
          onClick={handleNewConversation}
          title="New conversation"
          className="flex h-9 w-9 items-center justify-center rounded-lg text-slate-500 hover:bg-slate-100 active:bg-slate-200"
          aria-label="New conversation"
        >
          <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
          </svg>
        </button>
      </div>

      {/* Conversation (fills remaining space) */}
      <div className="min-h-0 flex-1 overflow-hidden">
        <ConversationThread
          messages={messages}
          onNew={handleNewConversation}
          mobile
          conversationTitle={conversationTitle}
          bundleTitle={bundleTitle}
          bundleExpiresAt={bundleExpiresAt}
          activeConversationBundleId={activeConversationBundleId}
          activeArchivedBundle={activeArchivedBundle}
          isReadOnly={messages.length > 0 && scope === null && !activeArchivedBundle}
          onContinueResearching={onContinueResearching}
          onDismissContinuation={onDismissContinuation}
          onSynthesizeNow={onSynthesizeNow}
          onContinueFromChoice={onContinueFromChoice}
        />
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
          hasWorkingGroup={hasWorkingGroup}
          activeArchivedBundle={activeArchivedBundle}
          disabled={messages.length > 0 && scope === null && !activeArchivedBundle}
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
          onOpenGuide={() => { setDrawerOpen(false); onOpenGuide() }}
          conversations={conversations}
          activeConversationId={activeConversationId}
          conversationsLoading={conversationsLoading}
          conversationTotal={conversationTotal}
          conversationLimit={conversationLimit}
          onSelectConversation={handleSelectConversation}
          onNewConversation={handleNewConversation}
          onDeleteConversation={onDeleteConversation}
          onRenameConversation={onRenameConversation}
          onImported={onImported}
          onClose={() => setDrawerOpen(false)}
          pendingNew={pendingNew}
          tutorialStep={tutorial.step}
          onWorkingGroupChange={onWorkingGroupChange}
          activeArchivedBundle={activeArchivedBundle}
          activeTab={sidebarTab}
          onActiveTabChange={onSidebarTabChange}
          mobile
        />
      </div>

      {/* PDF viewer (full-screen overlay) */}
      {viewerState.isOpen && (
        <div className="fixed inset-0 z-50 flex flex-col bg-white">
          <PdfViewer />
        </div>
      )}

    </div>
  )
}
