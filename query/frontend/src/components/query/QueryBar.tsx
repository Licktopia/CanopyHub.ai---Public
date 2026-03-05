/**
 * The query input bar — lives inside a resizable Panel so the user can drag
 * the top handle to give it more or less vertical space.
 *
 * When no scope is selected (scope === null), shows a prompt directing the user
 * to pick a bundle or document in the sidebar. Once a scope is chosen, the
 * normal textarea + send button appear, with a dismissible scope badge above.
 *
 * Scope state lives in App.tsx and is passed in — this component does not
 * own it so that the sidebar and query bar share the same scope.
 *
 * Always runs in agent mode — the Query/Template UI is hidden for now.
 */
import { useState, useRef, useEffect } from 'react'
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import { useTutorial } from '@/context/TutorialContext'

interface QueryBarProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onSend: (
    query: string,
    templateKey?: string,
    templateParams?: Record<string, string>,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
  ) => void
  onStop: () => void
  isQuerying: boolean
}

/** Human-readable label for the active scope badge. */
function scopeLabel(
  scope: QueryScope,
  documents: DocumentRecord[],
  bundles: BundleRecord[],
): string {
  if (scope.type === 'bundle') {
    return bundles.find((b) => b.bundle_id === scope.bundle_id)?.title ?? 'Bundle'
  }
  if (scope.type === 'document') {
    return documents.find((d) => d.document_id === scope.document_id)?.filename ?? 'Document'
  }
  return 'All documents'
}

export function QueryBar({
  documents,
  bundles,
  scope,
  onScopeChange,
  onSend,
  onStop,
  isQuerying,
}: QueryBarProps) {
  const [query, setQuery] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const { pendingInject, clearPendingInject } = useTutorial()

  // Typewriter animation for tutorial step 4.
  useEffect(() => {
    if (!pendingInject) return
    setQuery('')
    let i = 0
    const interval = setInterval(() => {
      i++
      setQuery(pendingInject.slice(0, i))
      if (i >= pendingInject.length) {
        clearInterval(interval)
        clearPendingInject()
      }
    }, 18)
    return () => clearInterval(interval)
  }, [pendingInject, clearPendingInject])

  function handleSend() {
    const trimmed = query.trim()
    if (!trimmed || isQuerying || !scope) return

    const documentId = scope.type === 'document' ? scope.document_id : null
    const bundleId = scope.type === 'bundle' ? scope.bundle_id : null

    onSend(trimmed, undefined, undefined, documentId, bundleId, true)
    setQuery('')
    textareaRef.current?.focus()
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
    if (e.key === 'Escape' && isQuerying) {
      onStop()
    }
  }

  const canSend = !!query.trim() && !isQuerying && scope !== null
  const isBundleScope = scope?.type === 'bundle'

  return (
    <div className="flex h-full flex-col border-t border-slate-200 bg-white px-4 pt-3 pb-2 shadow-sm">

      {scope === null ? (
        /* ── No scope selected: show prompt ── */
        <div className="flex flex-1 flex-col items-center justify-center gap-3 px-4 py-4 text-center">
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-slate-100">
            <svg className="h-5 w-5 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M21 21l-4.35-4.35M17 11A6 6 0 105 11a6 6 0 0012 0z" />
            </svg>
          </div>
          <div>
            <p className="text-sm font-medium text-slate-600">Select a scope to begin</p>
            <p className="mt-0.5 text-xs text-slate-400">
              Choose a bundle or document from the sidebar
            </p>
          </div>
        </div>
      ) : (
        /* ── Scope selected: show scope badge + textarea + send ── */
        <>
          {/* Scope badge */}
          <div
            className={`mb-2 flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 ${
              isBundleScope
                ? 'border-amber-200 bg-amber-50'
                : 'border-blue-200 bg-blue-50'
            }`}
          >
            {isBundleScope ? (
              <svg className="h-3.5 w-3.5 shrink-0 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
              </svg>
            ) : (
              <svg className="h-3.5 w-3.5 shrink-0 text-blue-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
            )}
            <span
              className={`flex-1 truncate text-xs font-medium ${
                isBundleScope ? 'text-amber-700' : 'text-blue-700'
              }`}
            >
              {scopeLabel(scope, documents, bundles)}
            </span>
            <button
              onClick={() => onScopeChange(null)}
              title="Clear scope"
              className={`shrink-0 rounded p-0.5 transition-colors ${
                isBundleScope
                  ? 'text-amber-400 hover:text-amber-600'
                  : 'text-blue-400 hover:text-blue-600'
              }`}
            >
              <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>

          {/* Textarea + send */}
          <div className="flex min-h-0 flex-1 items-end gap-2">
            <textarea
              ref={textareaRef}
              data-tutorial-id="query-input"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={isQuerying}
              placeholder="Ask a question about the selected scope…"
              className="h-full flex-1 resize-none rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-blue-400 focus:bg-white focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:opacity-50"
            />
            <div className="flex flex-col items-end justify-end gap-1 self-end">
              {isQuerying ? (
                <button
                  onClick={onStop}
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-red-500 text-white transition-colors hover:bg-red-600"
                  title="Stop (Esc)"
                >
                  <svg className="h-4 w-4" fill="currentColor" viewBox="0 0 24 24">
                    <rect x="6" y="6" width="12" height="12" rx="1" />
                  </svg>
                </button>
              ) : (
                <button
                  data-tutorial-id="send-button"
                  onClick={handleSend}
                  disabled={!canSend}
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-blue-600 text-white transition-colors hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-400"
                  title="Send (Enter)"
                >
                  <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 12h14M12 5l7 7-7 7" />
                  </svg>
                </button>
              )}
              <p className="text-xs text-slate-400 whitespace-nowrap">
                {isQuerying ? 'Esc to stop' : '⏎ send · ⇧⏎ newline'}
              </p>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
