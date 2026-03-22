/**
 * Left sidebar: app header, Chats / Documents tab switcher, user footer.
 *
 * Chats tab — ConversationList showing all saved conversations.
 * Documents tab — DocumentLibrary for scope selection (read-only).
 *
 * Document upload and bundle management live in the ingestion app
 * (frontend-ingestion/, port 5174).
 */
import { useState, useRef, useEffect } from 'react'
import type { BundleRecord, DocumentRecord, QueryScope, ConversationSummary } from '@/types/api'
import { DocumentLibrary } from '@/components/documents/DocumentLibrary'
import { ConversationList } from '@/components/conversation/ConversationList'
import { useConfig } from '@/context/ConfigContext'
import { useUser } from '@/context/AuthContext'
import { LANDING_URL } from '@/auth/cognitoConfig'
import client from '@/api/client'

interface SidebarProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoadingDocuments: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onStartTutorial: () => void
  onOpenGuide: () => void
  // Conversations
  conversations: ConversationSummary[]
  activeConversationId: string | null
  conversationsLoading: boolean
  conversationTotal: number
  conversationLimit: number
  onSelectConversation: (id: string) => void
  onNewConversation: () => void
  onDeleteConversation: (id: string) => void
  onRenameConversation: (id: string, title: string) => void
  onImported: () => void
  pendingNew?: boolean
  /** When provided (mobile drawer), renders a close button in the header. */
  onClose?: () => void
  /** On mobile the action menu is always visible; on desktop it's hover-only. */
  mobile?: boolean
  /** Current tutorial step — forces Documents tab active during tutorial steps 2–4. */
  tutorialStep?: number | null
  /** Notifies parent when the user changes the active working group. */
  onWorkingGroupChange?: (bundleId: string | null) => void
  /** Archived bundle for the active conversation — passed to DocumentLibrary so it
   *  can show the archived bundle's documents when the user switches to the Documents tab.
   *  Never shown in WorkingGroupPicker. */
  activeArchivedBundle?: BundleRecord | null
  /** Controlled active tab — lifted to App so query submission can switch to Chats. */
  activeTab: Tab
  onActiveTabChange: (tab: Tab) => void
}

type Tab = 'chats' | 'documents'

export function Sidebar({
  documents,
  bundles,
  isLoadingDocuments,
  scope,
  onScopeChange,
  onStartTutorial,
  onOpenGuide,
  conversations,
  activeConversationId,
  conversationsLoading,
  conversationTotal,
  conversationLimit,
  onSelectConversation,
  onNewConversation,
  onDeleteConversation,
  onRenameConversation,
  onImported,
  onClose,
  pendingNew = false,
  mobile = false,
  tutorialStep,
  onWorkingGroupChange,
  activeArchivedBundle,
  activeTab,
  onActiveTabChange,
}: SidebarProps) {
  const { version } = useConfig()
  const { user, logout } = useUser()

  // During tutorial steps 2–4 the spotlight targets (document-sidebar,
  // hawaii-bundle-header) live inside the Documents tab. Force it active so
  // they are visible and measurable. After the tutorial they stay on Documents,
  // which is also the correct default for a first-time user.
  useEffect(() => {
    if (tutorialStep === 2 || tutorialStep === 3 || tutorialStep === 4) {
      onActiveTabChange('documents')
    }
  }, [tutorialStep]) // eslint-disable-line react-hooks/exhaustive-deps
  const [menuOpen, setMenuOpen] = useState(false)
  const [editingUsername, setEditingUsername] = useState(false)
  const [newUsername, setNewUsername] = useState('')
  const [savingUsername, setSavingUsername] = useState(false)
  const menuRef = useRef<HTMLDivElement>(null)

  // Close menu on outside click
  useEffect(() => {
    if (!menuOpen) return
    function handleClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false)
        setEditingUsername(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [menuOpen])

  async function handleSaveUsername() {
    if (!newUsername.trim()) return
    setSavingUsername(true)
    try {
      await client.patch('/me', { username: newUsername.trim() })
      window.location.reload()
    } catch {
      // Best-effort
    } finally {
      setSavingUsername(false)
    }
  }

  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-200 bg-[#faf8f4] overflow-hidden">
      {/* App header */}
      <div className="border-b border-slate-200/70 px-4 py-3 flex items-center gap-3">
        <img src="/logo.png" alt="SIP Squirrel logo" className="h-14 w-14 object-contain flex-shrink-0 mix-blend-multiply" />
        <div className="flex-1 min-w-0">
          <h1 className="text-lg font-semibold leading-tight" style={{ fontFamily: "'Cormorant Garamond', serif" }}>
            <span className="text-[#2B6B2B]">SIP</span>
            <span className="text-[#78621C]"> Squirrel</span>
          </h1>
          <p className={`${mobile ? 'text-[11px]' : 'text-[9px]'} font-light text-[#1a2e1a] tracking-widest uppercase mt-0.5`} style={{ fontFamily: "'Cormorant Garamond', serif" }}>
            Regulatory Document Research Assistant
          </p>
        </div>
        <div className="shrink-0 flex items-center gap-1.5">
          <button
            onClick={onOpenGuide}
            title="Research guide"
            className="flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-slate-400 hover:border-[#6B7A2A] hover:text-[#6B7A2A] transition-colors"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 6.253v13m0-13C10.832 5.477 9.246 5 7.5 5S4.168 5.477 3 6.253v13C4.168 18.477 5.754 18 7.5 18s3.332.477 4.5 1.253m0-13C13.168 5.477 14.754 5 16.5 5c1.746 0 3.332.477 4.5 1.253v13C19.832 18.477 18.246 18 16.5 18c-1.746 0-3.332.477-4.5 1.253" />
            </svg>
          </button>
          <button
            onClick={onStartTutorial}
            title="Start tutorial"
            className="flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-xs font-bold text-slate-400 hover:border-blue-400 hover:text-blue-500 transition-colors"
          >
            ?
          </button>
          {onClose && (
            <button
              onClick={onClose}
              title="Close"
              className="flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-slate-400 hover:border-slate-400 hover:text-slate-600 transition-colors"
              aria-label="Close sidebar"
            >
              <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          )}
        </div>
      </div>

      {/* Tab switcher */}
      <div className="flex shrink-0 border-b border-slate-200/70">
        <button
          onClick={() => onActiveTabChange('documents')}
          className={`flex-1 py-2 ${mobile ? 'text-sm' : 'text-xs'} font-medium transition-colors ${
            activeTab === 'documents'
              ? 'border-b-2 border-[#6B7A2A] text-[#6B7A2A]'
              : 'text-slate-500 hover:text-slate-700'
          }`}
          data-tutorial-id="document-library"
        >
          Documents
        </button>
        <button
          onClick={() => onActiveTabChange('chats')}
          className={`flex-1 py-2 ${mobile ? 'text-sm' : 'text-xs'} font-medium transition-colors ${
            activeTab === 'chats'
              ? 'border-b-2 border-[#6B7A2A] text-[#6B7A2A]'
              : 'text-slate-500 hover:text-slate-700'
          }`}
        >
          Chats
        </button>
      </div>

      {/* Tab content (scrollable) — both are always rendered so tutorial selectors work */}
      <div className="flex flex-1 flex-col overflow-hidden">
        <div className={`flex flex-1 flex-col overflow-hidden ${activeTab === 'chats' ? '' : 'hidden'}`}>
          <ConversationList
            conversations={conversations}
            activeConversationId={activeConversationId}
            total={conversationTotal}
            limit={conversationLimit}
            isLoading={conversationsLoading}
            mobile={mobile}
            onSelect={onSelectConversation}
            onNew={onNewConversation}
            onDelete={onDeleteConversation}
            onRename={onRenameConversation}
            onImported={onImported}
            pendingNew={pendingNew}
          />
        </div>
        <div className={`flex flex-1 flex-col overflow-hidden ${activeTab === 'documents' ? '' : 'hidden'}`}>
          <DocumentLibrary
            documents={documents}
            bundles={bundles}
            isLoading={isLoadingDocuments}
            scope={scope}
            onScopeChange={onScopeChange}
            onWorkingGroupChange={onWorkingGroupChange}
            activeArchivedBundle={activeArchivedBundle}
          />
        </div>
      </div>

      {/* Footer: user info + settings gear + version */}
      <div className="border-t border-slate-100 px-3 py-2 space-y-1">
        {user && (
          <div className="relative flex flex-col gap-1.5" ref={menuRef}>
            <div className="flex items-center justify-between min-w-0">
              <div className="min-w-0">
                {user.username && (
                  <p className={`${mobile ? 'text-xs' : 'text-[11px]'} font-medium text-slate-600 truncate`} title={user.username}>
                    {user.username}
                  </p>
                )}
                <p className={`${mobile ? 'text-[11px]' : 'text-[10px]'} text-slate-400 truncate`} title={user.email}>
                  {user.email}
                </p>
              </div>
              <button
                onClick={() => { setMenuOpen(!menuOpen); setEditingUsername(false) }}
                title="Account settings"
                className="shrink-0 ml-2 flex h-6 w-6 items-center justify-center rounded-full text-slate-400 hover:bg-slate-200 hover:text-slate-600 transition-colors"
              >
                <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.066 2.573c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.573 1.066c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.066-2.573c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                  <path strokeLinecap="round" strokeLinejoin="round" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                </svg>
              </button>

              {/* Popover menu */}
              {menuOpen && (
                <div className="absolute bottom-full right-0 mb-1 w-52 rounded-lg border border-slate-200 bg-white py-1 shadow-lg z-50">
                  {editingUsername ? (
                    <div className="px-3 py-2 space-y-2">
                      <label className="text-[11px] font-medium text-slate-600">New username</label>
                      <input
                        type="text"
                        value={newUsername}
                        onChange={(e) => setNewUsername(e.target.value)}
                        className="w-full rounded border border-slate-300 px-2 py-1 text-xs text-slate-800 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                        placeholder={user.username || 'Enter username'}
                        autoFocus
                        onKeyDown={(e) => { if (e.key === 'Enter') void handleSaveUsername(); if (e.key === 'Escape') setEditingUsername(false) }}
                      />
                      <div className="flex gap-1">
                        <button
                          onClick={() => void handleSaveUsername()}
                          disabled={savingUsername || !newUsername.trim()}
                          className="flex-1 rounded bg-[#6B7A2A] px-2 py-1 text-[10px] font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 transition-colors"
                        >
                          {savingUsername ? 'Saving...' : 'Save'}
                        </button>
                        <button
                          onClick={() => setEditingUsername(false)}
                          className="flex-1 rounded border border-slate-200 px-2 py-1 text-[10px] text-slate-600 hover:bg-slate-50 transition-colors"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <button
                        onClick={() => { setNewUsername(user.username || ''); setEditingUsername(true) }}
                        className="w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors"
                      >
                        Change username
                      </button>
                      <a
                        href={`${LANDING_URL}#/change-password`}
                        className="block w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors"
                      >
                        Change password
                      </a>
                      {user.is_document_manager && import.meta.env.VITE_DASHBOARD_URL && (
                        <a
                          href={import.meta.env.VITE_DASHBOARD_URL}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="block w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors"
                        >
                          Analytics Dashboard
                        </a>
                      )}
                      <div className="my-1 border-t border-slate-100" />
                      <button
                        onClick={() => { setMenuOpen(false); logout() }}
                        className="w-full px-3 py-1.5 text-left text-xs text-red-600 hover:bg-red-50 transition-colors"
                      >
                        Sign out
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>{/* end top row */}
            <div className="flex items-center justify-between">
              <a
                href="https://canopyhub.ai"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-0.5 opacity-80 hover:opacity-100 transition-opacity"
              >
                <img src="/canopyhub-logo.png" alt="" className="h-7 w-7 object-contain -ml-1" />
                <span className="text-base font-light tracking-tight" style={{ fontFamily: "'Cormorant Garamond', serif" }}>
                  <span className="text-[#2B6B2B]">Canopy</span>
                  <span className="text-[#1a2e1a]">Hub</span>
                  <span className="text-[#C9A227]">.ai</span>
                </span>
              </a>
              <span className="text-[9px] text-slate-300 select-none">{version ? `v${version}` : ''}</span>
            </div>
          </div>
        )}
      </div>
    </aside>
  )
}
