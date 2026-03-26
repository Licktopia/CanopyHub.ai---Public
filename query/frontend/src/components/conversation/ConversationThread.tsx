/**
 * Scrollable conversation history with a header showing the conversation title.
 *
 * Scroll behaviour:
 *   - When a NEW message is added (count increases), scroll so the top of
 *     the new message is visible — streaming text flows down into view.
 *   - While only content changes (streaming tokens), leave the viewport alone
 *     so the user can read at their own pace.
 */
import { useEffect, useRef } from 'react'
import type { BundleRecord } from '@/types/api'
import type { Message } from '@/hooks/useConversation'
import { MessageBubble } from './MessageBubble'
import { prefetchPdf } from '@/utils/pdfCache'

interface ConversationThreadProps {
  messages: Message[]
  /** Called when the user wants to start a fresh conversation. */
  onNew: () => void
  /** Hide the New button — use on mobile where the top nav bar already has one. */
  mobile?: boolean
  /** Title of the active conversation (from DB). */
  conversationTitle?: string | null
  /** Bundle name for the active conversation. */
  bundleTitle?: string | null
  /** ISO-8601 UTC. Set when the active conversation's bundle will be deleted soon. */
  bundleExpiresAt?: string | null
  /** bundle_id of the active conversation. null means bundle was deleted (read-only). */
  activeConversationBundleId?: string | null
  /** True when the conversation's source documents are gone and no further queries are possible. */
  isReadOnly?: boolean
  /** Archived bundle fetched on-demand when the conversation references it. */
  activeArchivedBundle?: BundleRecord | null
  /** Resume research on a message that was cut short by max turns. */
  onContinueResearching?: (messageId: string) => void
  /** Dismiss the continuation banner on a message. */
  onDismissContinuation?: (messageId: string) => void
  /** Synthesize answer from collected evidence after max_turns_reached. */
  onSynthesizeNow?: (messageId: string) => void
  /** Continue researching after max_turns_reached. */
  onContinueFromChoice?: (messageId: string) => void
}

/** Returns true when expiry is within 30 days from now. */
function isExpiringSoon(expiresAt: string | null | undefined): boolean {
  if (!expiresAt) return false
  const msUntilExpiry = new Date(expiresAt).getTime() - Date.now()
  return msUntilExpiry > 0 && msUntilExpiry < 30 * 24 * 60 * 60 * 1000
}

function formatExpiryDate(expiresAt: string): string {
  return new Date(expiresAt).toLocaleDateString(undefined, {
    year: 'numeric', month: 'long', day: 'numeric',
  })
}

const isActivelyStreaming = (messages: Message[]) =>
  messages.some(m => m.isStreaming && (m.answer?.length ?? 0) > 0)

export function ConversationThread({ messages, onNew, mobile = false, conversationTitle, bundleTitle, bundleExpiresAt, activeConversationBundleId, isReadOnly = false, activeArchivedBundle = null, onContinueResearching, onDismissContinuation, onSynthesizeNow, onContinueFromChoice }: ConversationThreadProps) {
  const streaming = isActivelyStreaming(messages)
  const bottomRef = useRef<HTMLDivElement>(null)
  const prevCountRef = useRef(0)

  useEffect(() => {
    if (messages.length > prevCountRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
      prevCountRef.current = messages.length
    }
  }, [messages])

  useEffect(() => {
    const seen = new Set<string>()
    for (const msg of messages) {
      const sources = msg.allSources ?? msg.sources ?? []
      for (const src of sources) {
        if (!seen.has(src.document_id)) {
          seen.add(src.document_id)
          prefetchPdf(src.document_id)
        }
      }
    }
  }, [messages])

  const exchangeCount = Math.ceil(messages.length / 2)

  return (
    <div data-tutorial-id="conversation-area" className="flex h-full flex-col overflow-hidden">
      {/* Toolbar — always visible */}
      <div className="flex shrink-0 items-center justify-between border-b border-slate-100 bg-white px-4 py-2 min-h-[40px]">
        <div className="min-w-0 flex-1">
          {conversationTitle ? (
            <p className={`truncate ${mobile ? 'text-sm' : 'text-xs'} font-medium text-slate-700`} title={conversationTitle}>
              {conversationTitle}
            </p>
          ) : (
            <span className={`${mobile ? 'text-sm' : 'text-xs'} font-medium text-slate-400`}>
              {messages.length > 0
                ? `${exchangeCount} exchange${exchangeCount !== 1 ? 's' : ''}`
                : 'New conversation'}
            </span>
          )}
          {bundleTitle && conversationTitle && (
            <p className={`truncate ${mobile ? 'text-xs' : 'text-[10px]'} text-slate-400`} title={bundleTitle}>
              {bundleTitle}
            </p>
          )}
        </div>
        {!mobile && (
          <div className="flex shrink-0 items-center gap-2">
            <button
              onClick={onNew}
              disabled={messages.length === 0}
              className="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-slate-400"
              title="Start a new conversation"
            >
              <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
              </svg>
              New
            </button>
          </div>
        )}
      </div>

      {/* Pinned banners — sit between toolbar and scroll area, never scroll away */}
      {messages.length > 0 && (isReadOnly || activeArchivedBundle || (isExpiringSoon(bundleExpiresAt) && activeConversationBundleId !== null)) && (
        <div className="shrink-0 flex flex-col gap-1.5 border-b border-slate-100 bg-white px-4 py-2">
          {/* Read-only banner — shown when the source documents have been deleted */}
          {isReadOnly && !activeArchivedBundle && (
            <div className={`flex items-start gap-2 rounded-md border border-slate-200 bg-slate-50 px-3 py-2.5 ${mobile ? 'text-sm' : 'text-xs'} text-slate-500`}>
              <svg className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              <span>Source documents for this research session have been removed. This conversation is read-only.</span>
            </div>
          )}

          {/* Archived bundle info — shown when the conversation's bundle has been superseded */}
          {activeArchivedBundle && (
            <div className={`flex items-start gap-2 rounded-md border border-blue-200 bg-blue-50 px-3 py-2.5 ${mobile ? 'text-sm' : 'text-xs'} text-blue-800`}>
              <svg className="mt-0.5 h-3.5 w-3.5 shrink-0 text-blue-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              <span>
                This conversation uses an older document set. Follow-up questions still work, but consider starting a new chat to use the latest documents.
              </span>
            </div>
          )}

          {/* Expiry warning — shown when bundle will be deleted within 30 days */}
          {isExpiringSoon(bundleExpiresAt) && activeConversationBundleId !== null && (
            <div className={`flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2.5 ${mobile ? 'text-sm' : 'text-xs'} text-amber-800`}>
              <svg className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
              </svg>
              <span>
                The documents this research was based on will be removed on{' '}
                <strong>{formatExpiryDate(bundleExpiresAt!)}</strong>. Export any findings you need before then.
              </span>
            </div>
          )}
        </div>
      )}

      {/* Empty state */}
      {messages.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-4 text-center px-6">
          <svg className="h-14 w-14 text-slate-300" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
            </svg>
          <div>
            <p className="font-lora text-lg font-semibold text-slate-700">SIP Squirrel</p>
            <p className="mt-1.5 text-sm text-slate-400 leading-relaxed max-w-xs">
              Select a document or working group, then ask questions — answers come with exact page citations.
            </p>
          </div>
        </div>
      ) : (
        <div className="relative flex flex-1 flex-col overflow-hidden">
        {/* Streaming chip — overlays the scroll area at the bottom */}
        <div
          className={`absolute bottom-3 left-0 right-0 z-10 flex justify-center transition-all duration-300 pointer-events-none ${
            streaming ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-1'
          }`}
        >
          <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-3 py-1 text-xs text-slate-500 shadow-sm">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
            Writing…
          </span>
        </div>
        <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4 custom-scrollbar">
          <div className="shrink-0" />
          {messages.map((message) => (
            <div key={message.id} className="animate-message-in">
              <MessageBubble message={message} onContinueResearching={onContinueResearching} onDismissContinuation={onDismissContinuation} onSynthesizeNow={onSynthesizeNow} onContinueFromChoice={onContinueFromChoice} />
            </div>
          ))}
          <div ref={bottomRef} />
        </div>
        </div>
      )}

    </div>
  )
}
