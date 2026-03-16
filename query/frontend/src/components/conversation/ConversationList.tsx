/**
 * Conversation list for the sidebar "Chats" tab.
 *
 * Shows all saved conversations, most-recent-first. The active conversation
 * is highlighted with a left border accent. Each item has a [···] action menu
 * for rename and delete — hover-only on desktop, always visible on mobile.
 */
import { useState, useRef, useEffect } from 'react'
import type { ConversationSummary } from '@/types/api'

// ── Timestamp formatting ──────────────────────────────────────────────────────

function formatTimestamp(iso: string | null): string {
  if (!iso) return ''
  const date = new Date(iso)
  const now = new Date()
  const diffMs = now.getTime() - date.getTime()
  const diffMin = Math.floor(diffMs / 60_000)
  const diffHrs = Math.floor(diffMs / 3_600_000)
  const diffDays = Math.floor(diffMs / 86_400_000)

  // Same calendar day → relative
  const isToday =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()

  if (isToday) {
    if (diffMin < 1) return 'just now'
    if (diffMin < 60) return `${diffMin}m ago`
    return `${diffHrs}h ago`
  }

  // Yesterday
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  const isYesterday =
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate()
  if (isYesterday) return 'yesterday'

  // Within 7 days
  if (diffDays < 7) return `${diffDays}d ago`

  // Older — absolute date
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

// ── Item action menu ──────────────────────────────────────────────────────────

interface ActionMenuProps {
  conversationId: string
  title: string
  onRename: (id: string, newTitle: string) => void
  onDelete: (id: string) => void
  mobile: boolean
}

function ActionMenu({ conversationId, title, onRename, onDelete, mobile }: ActionMenuProps) {
  const [open, setOpen] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [newTitle, setNewTitle] = useState(title)
  const menuRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  // Close on outside click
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

  // Focus input when rename mode activates
  useEffect(() => {
    if (renaming) {
      setNewTitle(title)
      setTimeout(() => inputRef.current?.select(), 50)
    }
  }, [renaming, title])

  function handleRenameSubmit() {
    const trimmed = newTitle.trim()
    if (trimmed && trimmed !== title) {
      onRename(conversationId, trimmed)
    }
    setOpen(false)
    setRenaming(false)
  }

  return (
    <div
      ref={menuRef}
      className={`relative shrink-0 ${mobile ? '' : 'opacity-0 group-hover:opacity-100'} transition-opacity`}
      onClick={(e) => e.stopPropagation()}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        title="More options"
        className="flex h-5 w-5 items-center justify-center rounded text-slate-400 hover:bg-slate-200 hover:text-slate-600 transition-colors"
      >
        <svg className="h-3.5 w-3.5" fill="currentColor" viewBox="0 0 20 20">
          <path d="M6 10a2 2 0 11-4 0 2 2 0 014 0zM12 10a2 2 0 11-4 0 2 2 0 014 0zM18 10a2 2 0 11-4 0 2 2 0 014 0z" />
        </svg>
      </button>

      {open && (
        <div className="absolute right-0 top-6 z-50 w-44 rounded-lg border border-slate-200 bg-white py-1 shadow-lg">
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
                onClick={() => { setOpen(false); onDelete(conversationId) }}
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
}: ConversationListProps) {
  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      {/* Section header */}
      <div className="flex shrink-0 items-center justify-between border-b border-slate-200/70 px-3 py-2">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          {total > 0 ? `${total} / ${limit}` : 'Chats'}
        </span>
        <button
          onClick={onNew}
          title="New conversation"
          className="flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-slate-500 hover:border-[#6B7A2A] hover:text-[#6B7A2A] transition-colors"
        >
          <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
          </svg>
        </button>
      </div>

      {/* List */}
      <div className="flex-1 overflow-y-auto custom-scrollbar">
        {isLoading && conversations.length === 0 && (
          <div className="flex items-center justify-center py-8">
            <div className="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-[#6B7A2A]" />
          </div>
        )}

        {!isLoading && conversations.length === 0 && (
          <div className="flex flex-col items-center gap-2 px-4 py-8 text-center">
            <svg className="h-8 w-8 text-slate-300" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.5}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
            </svg>
            <p className="text-xs text-slate-400">No saved conversations yet</p>
          </div>
        )}

        {conversations.map((conv) => {
          const isActive = conv.conversation_id === activeConversationId
          return (
            <button
              key={conv.conversation_id}
              onClick={() => onSelect(conv.conversation_id)}
              className={`group relative w-full border-b border-slate-100 px-3 py-2.5 text-left transition-colors last:border-0 hover:bg-slate-100 ${
                isActive ? 'bg-slate-100' : ''
              }`}
            >
              {/* Left accent bar for active item */}
              {isActive && (
                <span className="absolute inset-y-0 left-0 w-0.5 rounded-r bg-[#6B7A2A]" />
              )}

              <div className="flex items-start gap-1.5">
                <div className="min-w-0 flex-1">
                  <p className={`truncate text-xs font-medium leading-tight ${isActive ? 'text-slate-800' : 'text-slate-700'}`}>
                    {conv.title}
                  </p>
                  <p className="mt-0.5 text-[10px] text-slate-400 truncate">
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

                <ActionMenu
                  conversationId={conv.conversation_id}
                  title={conv.title}
                  onRename={onRename}
                  onDelete={onDelete}
                  mobile={mobile}
                />
              </div>
            </button>
          )
        })}
      </div>
    </div>
  )
}
