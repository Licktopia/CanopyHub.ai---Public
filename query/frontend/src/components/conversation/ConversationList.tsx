/**
 * Conversation list for the sidebar "Chats" tab.
 *
 * Shows all saved conversations, most-recent-first. The active conversation
 * is highlighted with a left border accent. Each item has a [···] action menu
 * for rename, export, save to device, and delete — hover-only on desktop,
 * always visible on mobile.
 *
 * Import: a file picker at the top loads a previously-exported JSON file.
 */
import { useState, useRef, useEffect } from 'react'
import type { ConversationSummary } from '@/types/api'
import { downloadConversation, importConversation, generateSummary, updateSummary } from '@/api/conversations'
import { ExportDialog } from './ExportDialog'

// ── Timestamp formatting ──────────────────────────────────────────────────────

function formatTimestamp(iso: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  const now = new Date()
  const diffMs = now.getTime() - date.getTime()
  const diffMin = Math.floor(diffMs / 60_000)
  const diffHrs = Math.floor(diffMs / 3_600_000)
  const diffDays = Math.floor(diffMs / 86_400_000)

  const isToday =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()

  if (isToday) {
    if (diffMin < 1) return 'just now'
    if (diffMin < 60) return `${diffMin}m ago`
    return `${diffHrs}h ago`
  }

  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  const isYesterday =
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate()
  if (isYesterday) return 'yesterday'

  if (diffDays < 7) return `${diffDays}d ago`
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function isSummaryStale(conv: ConversationSummary): boolean {
  if (!conv.summary || !conv.last_message_at || !conv.summary_generated_at) return false
  return conv.last_message_at > conv.summary_generated_at
}

/** Returns true when the conversation's source documents have been purged. */
function isBundleRemoved(conv: ConversationSummary): boolean {
  return conv.bundle_id === null && conv.message_count > 0
}

/** Returns true when the bundle expires within BUNDLE_WARNING_DAYS (30 days). */
function isBundleSoonExpiring(conv: ConversationSummary): boolean {
  if (!conv.bundle_expires_at) return false
  const expiresMs = new Date(conv.bundle_expires_at).getTime()
  const warnMs = 30 * 24 * 60 * 60 * 1000 // 30 days
  return expiresMs - Date.now() <= warnMs && expiresMs > Date.now()
}

// ── Item action menu ──────────────────────────────────────────────────────────

interface ActionMenuProps {
  conv: ConversationSummary
  onRename: (id: string, newTitle: string) => void
  onDelete: (id: string) => void
  onExportDialog: (conv: ConversationSummary) => void
  onSaveToDevice: (id: string) => void
  onGenerateSummary: (id: string) => void
  generatingSummary: boolean
  mobile: boolean
}

function ActionMenu({ conv, onRename, onDelete, onExportDialog, onSaveToDevice, onGenerateSummary, generatingSummary }: ActionMenuProps) {
  const [open, setOpen] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [newTitle, setNewTitle] = useState(conv.title)
  const menuRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!open) return
    function handle(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setOpen(false)
        setRenaming(false)
      }
    }
    document.addEventListener('mousedown', handle)
    return () => document.removeEventListener('mousedown', handle)
  }, [open])

  useEffect(() => {
    if (renaming) {
      setNewTitle(conv.title)
      setTimeout(() => inputRef.current?.select(), 50)
    }
  }, [renaming, conv.title])

  function handleRenameSubmit() {
    const trimmed = newTitle.trim()
    if (trimmed && trimmed !== conv.title) {
      onRename(conv.conversation_id, trimmed)
    }
    setOpen(false)
    setRenaming(false)
  }

  return (
    <div
      ref={menuRef}
      className="relative shrink-0 transition-opacity"
      onClick={(e) => e.stopPropagation()}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        title="More options"
        className="flex h-6 w-6 items-center justify-center rounded text-slate-400 hover:bg-slate-200 hover:text-slate-600 transition-colors"
      >
        <svg className="h-3.5 w-3.5" fill="currentColor" viewBox="0 0 20 20">
          <path d="M6 10a2 2 0 11-4 0 2 2 0 014 0zM12 10a2 2 0 11-4 0 2 2 0 014 0zM18 10a2 2 0 11-4 0 2 2 0 014 0z" />
        </svg>
      </button>

      {open && (
        <div className="absolute right-0 top-6 z-50 w-48 rounded-lg border border-slate-200 bg-white py-1 shadow-lg">
          {renaming ? (
            <div className="px-3 py-2 space-y-1.5">
              <input
                ref={inputRef}
                type="text"
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                className="w-full rounded border border-slate-300 px-2 py-1 text-xs text-slate-800 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                onKeyDown={(e) => {
                  if (e.key === 'Enter') handleRenameSubmit()
                  if (e.key === 'Escape') { setOpen(false); setRenaming(false) }
                }}
              />
              <div className="flex gap-1">
                <button
                  onClick={handleRenameSubmit}
                  className="flex-1 rounded bg-[#6B7A2A] px-2 py-1 text-[10px] font-medium text-white hover:bg-[#5a6622] transition-colors"
                >
                  Save
                </button>
                <button
                  onClick={() => { setOpen(false); setRenaming(false) }}
                  className="flex-1 rounded border border-slate-200 px-2 py-1 text-[10px] text-slate-600 hover:bg-slate-50 transition-colors"
                >
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <>
              <button
                onClick={() => setRenaming(true)}
                className="w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors"
              >
                Rename
              </button>
              <div className="my-0.5 border-t border-slate-100" />
              <button
                onClick={() => { setOpen(false); onSaveToDevice(conv.conversation_id) }}
                className="w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors"
              >
                Save to device
              </button>
              <button
                onClick={() => { setOpen(false); onExportDialog(conv) }}
                className="w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors"
              >
                Export (PDF / Word)
              </button>
              <button
                onClick={() => { setOpen(false); onGenerateSummary(conv.conversation_id) }}
                disabled={generatingSummary}
                className="w-full px-3 py-1.5 text-left text-xs text-slate-700 hover:bg-slate-50 transition-colors disabled:opacity-50"
              >
                {generatingSummary
                  ? 'Generating…'
                  : conv.summary ? 'Regenerate summary' : 'Generate summary'}
              </button>
              <div className="my-0.5 border-t border-slate-100" />
              <button
                onClick={() => { setOpen(false); onDelete(conv.conversation_id) }}
                className="w-full px-3 py-1.5 text-left text-xs text-red-600 hover:bg-red-50 transition-colors"
              >
                Delete
              </button>
            </>
          )}
        </div>
      )}
    </div>
  )
}

// ── Main list ─────────────────────────────────────────────────────────────────

interface ConversationListProps {
  conversations: ConversationSummary[]
  activeConversationId: string | null
  total: number
  limit: number
  isLoading: boolean
  mobile: boolean
  onSelect: (id: string) => void
  onNew: () => void
  onDelete: (id: string) => void
  onRename: (id: string, title: string) => void
  onImported: () => void
  /** When true, a "New Conversation" placeholder is shown at the top of the list. */
  pendingNew?: boolean
}

export function ConversationList({
  conversations,
  activeConversationId,
  total,
  limit,
  isLoading,
  mobile,
  onSelect,
  onNew,
  onDelete,
  onRename,
  onImported,
  pendingNew = false,
}: ConversationListProps) {
  const [exportTarget, setExportTarget] = useState<ConversationSummary | null>(null)
  const [summaryModal, setSummaryModal] = useState<ConversationSummary | null>(null)
  const [editingSummary, setEditingSummary] = useState(false)
  const [editedSummaryText, setEditedSummaryText] = useState('')
  const [savingSummary, setSavingSummary] = useState(false)
  const [importError, setImportError] = useState<string | null>(null)
  const [generatingSummaryFor, setGeneratingSummaryFor] = useState<string | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  async function handleGenerateSummary(id: string) {
    setGeneratingSummaryFor(id)
    try {
      await generateSummary(id)
      onImported()
    } catch {
      setImportError('Failed to generate summary.')
    } finally {
      setGeneratingSummaryFor(null)
    }
  }

  async function handleSaveSummary(id: string) {
    const trimmed = editedSummaryText.trim()
    if (!trimmed) return
    setSavingSummary(true)
    try {
      await updateSummary(id, trimmed)
      onImported() // refresh sidebar list
      setEditingSummary(false)
      setSummaryModal(null)
    } catch {
      // leave modal open so user can retry
    } finally {
      setSavingSummary(false)
    }
  }

  async function handleSaveToDevice(id: string) {
    try {
      await downloadConversation(id, 'json', false)
    } catch {
      // Silently fail — user sees no download
    }
  }

  function handleImportClick() {
    setImportError(null)
    fileInputRef.current?.click()
  }

  async function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]
    if (!file) return
    e.target.value = ''  // reset so same file can be re-selected

    try {
      const text = await file.text()
      const data = JSON.parse(text) as Record<string, unknown>
      if (!data.title || !Array.isArray(data.messages)) {
        setImportError('Invalid conversation file.')
        return
      }
      await importConversation(data)
      onImported()
    } catch (err) {
      if (err instanceof Error && err.message.includes('limit')) {
        setImportError('Conversation limit reached. Delete one first.')
      } else {
        setImportError('Failed to import. Check the file is a valid export.')
      }
    }
  }

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      {/* Section header */}
      <div className="flex shrink-0 items-center justify-between border-b border-slate-200/70 px-3 py-2">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          {total > 0 ? `${total} / ${limit}` : 'Chats'}
        </span>
        <div className="flex items-center gap-1">
          {/* Import button */}
          <button
            onClick={handleImportClick}
            title="Import from device"
            className="flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-slate-500 hover:border-[#6B7A2A] hover:text-[#6B7A2A] transition-colors"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-8l-4-4m0 0L8 8m4-4v12" />
            </svg>
          </button>
          {/* New conversation button */}
          <button
            onClick={onNew}
            disabled={pendingNew || conversations.length === 0}
            title="New conversation"
            className="flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-slate-500 hover:border-[#6B7A2A] hover:text-[#6B7A2A] transition-colors disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-slate-200 disabled:hover:text-slate-500"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
            </svg>
          </button>
        </div>
      </div>

      {/* Import error */}
      {importError && (
        <div className="shrink-0 mx-3 mt-2 rounded-md bg-red-50 px-3 py-2 text-[10px] text-red-600 flex items-start justify-between gap-2">
          <span>{importError}</span>
          <button onClick={() => setImportError(null)} className="shrink-0 text-red-400 hover:text-red-600">✕</button>
        </div>
      )}

      {/* Hidden file input for import */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".json"
        className="hidden"
        onChange={(e) => void handleFileChange(e)}
      />

      {/* List */}
      <div className="flex-1 overflow-y-auto custom-scrollbar">
        {isLoading && conversations.length === 0 && (
          <div className="flex items-center justify-center py-8">
            <div className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-[#6B7A2A]" />
          </div>
        )}

        {!isLoading && conversations.length === 0 && !pendingNew && (
          <div className="flex flex-col items-center gap-2 px-4 py-8 text-center">
            <svg className="h-8 w-8 text-slate-300" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.5}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
            </svg>
            <p className="text-xs text-slate-400">No saved conversations yet</p>
          </div>
        )}

        {/* Pending placeholder — shown immediately when user clicks New Conversation */}
        {pendingNew && (
          <div className="relative border-b border-slate-100 px-3 py-2.5 bg-[#6B7A2A]/10">
            <span className="absolute inset-y-0 left-0 w-0.5 rounded-r bg-[#6B7A2A]" />
            <p className={`truncate ${mobile ? 'text-sm' : 'text-xs'} font-medium leading-tight text-slate-500 italic`}>
              New Conversation
            </p>
            <p className={`mt-0.5 ${mobile ? 'text-xs' : 'text-[10px]'} text-slate-400`}>Just started</p>
          </div>
        )}

        {conversations.map((conv) => {
          const isActive = conv.conversation_id === activeConversationId
          return (
            <button
              key={conv.conversation_id}
              onClick={() => onSelect(conv.conversation_id)}
              className={`group relative w-full border-b border-slate-100 px-3 py-2.5 text-left transition-colors last:border-0 ${
                isActive ? 'bg-[#6B7A2A]/10 hover:bg-[#6B7A2A]/10' : 'hover:bg-slate-100'
              }`}
            >
              {isActive && (
                <span className="absolute inset-y-0 left-0 w-0.5 rounded-r bg-[#6B7A2A]" />
              )}

              <div className="flex items-start gap-1.5">
                <div className="min-w-0 flex-1">
                  <p className={`truncate ${mobile ? 'text-sm' : 'text-xs'} font-medium leading-tight ${isActive ? 'text-slate-800' : 'text-slate-700'}`}>
                    {conv.title}
                  </p>
                  <p className={`mt-0.5 ${mobile ? 'text-xs' : 'text-[10px]'} text-slate-400 truncate`}>
                    {conv.bundle_title
                      ? conv.bundle_title
                      : conv.message_count === 1
                        ? '1 exchange'
                        : `${conv.message_count} exchanges`}
                    {conv.last_message_at && (
                      <> · {formatTimestamp(conv.last_message_at)}</>
                    )}
                  </p>
                </div>

                {/* Source removed icon — shown when the bundle has been purged */}
                {isBundleRemoved(conv) && (
                  <span
                    title="Source documents have been removed"
                    className="shrink-0 mt-0.5 text-slate-400"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8l1 12a2 2 0 002 2h8a2 2 0 002-2L19 8M10 12v4M14 12v4" />
                    </svg>
                  </span>
                )}

                {/* Expiry warning clock — shown when bundle expires within 30 days */}
                {isBundleSoonExpiring(conv) && (
                  <span
                    title={`Source documents expire ${new Date(conv.bundle_expires_at!).toLocaleDateString()}`}
                    className="shrink-0 mt-0.5 text-amber-500"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
                    </svg>
                  </span>
                )}

                {/* Right-side button column: summary icons + action menu in one row */}
                <div className="shrink-0 flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                  {conv.summary && isSummaryStale(conv) && (
                    <button
                      onClick={() => void handleGenerateSummary(conv.conversation_id)}
                      title="Summary is outdated — click to regenerate"
                      disabled={generatingSummaryFor === conv.conversation_id}
                      className={`relative -top-px flex h-6 w-6 items-center justify-center rounded leading-none transition-colors disabled:opacity-40 hover:bg-slate-200 ${isActive ? 'text-amber-600 hover:text-amber-700' : 'text-slate-400 hover:text-slate-600'}`}
                    >
                      {generatingSummaryFor === conv.conversation_id ? '…' : '↻'}
                    </button>
                  )}
                  {conv.summary && (
                    <button
                      onClick={() => setSummaryModal(conv)}
                      title="View full summary"
                      className={`flex h-6 w-6 items-center justify-center rounded transition-colors hover:bg-slate-200 ${isActive ? 'text-[#6B7A2A] hover:text-[#5a6622]' : 'text-slate-400 hover:text-slate-600'}`}
                    >
                      <svg className="h-4 w-4" viewBox="0 0 24 24" fill="currentColor">
                        <path d="M12 2l2.09 6.26L20 10l-5.91 1.74L12 18l-2.09-6.26L4 10l5.91-1.74L12 2z" />
                      </svg>
                    </button>
                  )}
                  <ActionMenu
                    conv={conv}
                    onRename={onRename}
                    onDelete={onDelete}
                    onExportDialog={setExportTarget}
                    onSaveToDevice={handleSaveToDevice}
                    onGenerateSummary={handleGenerateSummary}
                    generatingSummary={generatingSummaryFor === conv.conversation_id}
                    mobile={mobile}
                  />
                </div>
              </div>
            </button>
          )
        })}
      </div>

      {/* Export dialog (rendered at root level via portal-like absolute) */}
      {exportTarget && (
        <ExportDialog
          conversationId={exportTarget.conversation_id}
          hasSummary={!!exportTarget.summary}
          onClose={() => setExportTarget(null)}
        />
      )}

      {/* Summary modal */}
      {summaryModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-6"
          onClick={() => { setSummaryModal(null); setEditingSummary(false) }}
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Header */}
            <div className="flex items-start justify-between border-b border-slate-100 px-6 py-5">
              <div className="flex items-center gap-3 min-w-0 flex-1 pr-4">
                <div className="shrink-0 flex h-9 w-9 items-center justify-center rounded-xl bg-[#6B7A2A]/10">
                  <svg className="h-5 w-5 text-[#6B7A2A]" viewBox="0 0 24 24" fill="currentColor">
                    <path d="M12 2l2.09 6.26L20 10l-5.91 1.74L12 18l-2.09-6.26L4 10l5.91-1.74L12 2z" />
                  </svg>
                </div>
                <div className="min-w-0">
                  <h2 className="text-sm font-semibold text-slate-800">Executive Summary</h2>
                  <p className="mt-0.5 truncate text-xs text-slate-400" title={summaryModal.title}>
                    {summaryModal.title}
                  </p>
                </div>
              </div>
              <button
                onClick={() => { setSummaryModal(null); setEditingSummary(false) }}
                className="shrink-0 rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600 transition-colors"
                title="Close"
              >
                <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            </div>

            {/* Body */}
            <div className="px-6 py-5">
              {editingSummary ? (
                <>
                  <textarea
                    className="w-full rounded-lg border border-slate-300 px-3 py-2.5 text-sm leading-relaxed text-slate-700 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-2 focus:ring-[#6B7A2A]/20 custom-scrollbar"
                    rows={9}
                    value={editedSummaryText}
                    onChange={(e) => setEditedSummaryText(e.target.value)}
                    autoFocus
                  />
                  <div className="mt-4 flex justify-end gap-2">
                    <button
                      onClick={() => setEditingSummary(false)}
                      className="rounded-lg px-4 py-2 text-sm text-slate-600 hover:bg-slate-100 transition-colors"
                    >
                      Cancel
                    </button>
                    <button
                      onClick={() => void handleSaveSummary(summaryModal.conversation_id)}
                      disabled={savingSummary || !editedSummaryText.trim()}
                      className="rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-60 transition-colors"
                    >
                      {savingSummary ? 'Saving…' : 'Save'}
                    </button>
                  </div>
                </>
              ) : (
                <>
                  <div className="max-h-72 overflow-y-auto custom-scrollbar">
                    <p className="text-sm leading-relaxed text-slate-600 whitespace-pre-wrap">{summaryModal.summary}</p>
                  </div>
                  <div className="mt-4 flex justify-end">
                    <button
                      onClick={() => { setEditingSummary(true); setEditedSummaryText(summaryModal.summary ?? '') }}
                      className="rounded-lg border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-50 hover:border-slate-300 transition-colors"
                    >
                      Edit
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
