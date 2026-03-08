/**
 * Scrollable conversation history with a persistent "Clear chat" button in the header.
 *
 * Scroll behaviour:
 *   - When a NEW message is added (count increases), scroll so the top of
 *     the new message is visible — streaming text flows down into view.
 *   - While only content changes (streaming tokens), leave the viewport alone
 *     so the user can read at their own pace.
 */
import { useEffect, useRef } from 'react'
import type { Message } from '@/hooks/useConversation'
import { MessageBubble } from './MessageBubble'
import { prefetchPdf } from '@/utils/pdfCache'

interface ConversationThreadProps {
  messages: Message[]
  onClear: () => void
}

export function ConversationThread({ messages, onClear }: ConversationThreadProps) {
  const lastMessageRef = useRef<HTMLDivElement>(null)
  const prevCountRef = useRef(0)

  // When a new message pair is added, scroll so the top of the new assistant
  // response is visible — the user reads from the beginning.
  useEffect(() => {
    if (messages.length > prevCountRef.current) {
      lastMessageRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      prevCountRef.current = messages.length
    }
  }, [messages])

  // Prefetch PDFs for all cited sources as soon as they arrive.
  // onSources fires at the very start of the stream (before tokens), so we
  // can prefetch immediately — no need to wait for isStreaming to flip false.
  // pdfCache.prefetchPdf is idempotent and silently swallows errors.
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

  return (
    <div data-tutorial-id="conversation-area" className="flex h-full flex-col overflow-hidden">
      {/* Toolbar — always visible */}
      <div className="flex shrink-0 items-center justify-between border-b border-slate-100 bg-white px-4 py-2">
        <span className="text-xs font-medium text-slate-400">
          {messages.length > 0 ? `${Math.ceil(messages.length / 2)} exchange${Math.ceil(messages.length / 2) !== 1 ? 's' : ''}` : 'No conversation'}
        </span>
        {messages.length > 0 && (
          <button
            onClick={onClear}
            className="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-slate-400 transition-colors hover:bg-red-50 hover:text-red-500"
            title="Clear conversation"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
            Clear chat
          </button>
        )}
      </div>

      {/* Empty state */}
      {messages.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
          <div className="rounded-full bg-slate-100 p-4">
            <svg className="h-8 w-8 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6M5 8h14M5 16h14M3 20l1.35-4.05A7.963 7.963 0 013 12a9 9 0 1118 0 9 9 0 01-4.35 6.05L18 20H3z" />
            </svg>
          </div>
          <div>
            <p className="text-sm font-medium text-slate-600">SIP Document Analyzer</p>
            <p className="mt-1 text-xs text-slate-400">Ask a question to get started.</p>
          </div>
        </div>
      ) : (
        <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4">
          {/* Zero-height spacer: gap-4 turns it into 1rem breathing room at top
              without adding padding-top to the scroll container, so sticky top-0
              on ThinkingSection sticks flush with the visible edge. */}
          <div className="shrink-0" />
          {messages.map((message, i) => (
            <div
              key={message.id}
              ref={i === messages.length - 1 ? lastMessageRef : undefined}
            >
              <MessageBubble message={message} />
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
