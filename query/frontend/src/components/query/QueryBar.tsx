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
 * @ mention system:
 *   Typing '@' opens a document popover filtered by the text that follows.
 *   Selecting a document inserts its label and tracks its ID as a mention hint
 *   sent alongside the query to help the agent resolve document references.
 *
 * Always runs in agent mode — the Query/Template UI is hidden for now.
 */
import { useState, useRef, useEffect } from 'react'
import type { BundleRecord, DocumentRecord, QualityTier, QueryScope } from '@/types/api'
import { useTutorial } from '@/context/TutorialContext'
import { useVoiceInput } from '@/hooks/useVoiceInput'
import { DocumentMentionPopover } from './DocumentMentionPopover'
import { TierSelector } from './TierSelector'
import { VoiceMicButton } from './VoiceMicButton'

interface QueryBarProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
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
  isQuerying: boolean
  /** When true, adjusts layout for the mobile single-column view. */
  mobile?: boolean
  /** When true, renders the mic button for voice input (VOICE_INPUT_ENABLED). */
  voiceEnabled?: boolean
  /** True when the user has selected a working group in the sidebar. */
  hasWorkingGroup?: boolean
  /** When true, disables all input — used when the active conversation is read-only (bundle deleted). */
  disabled?: boolean
  /** Archived bundle fetched on-demand — used as a fallback for the scope label display. */
  activeArchivedBundle?: BundleRecord | null
}

/** Human-readable label for the active scope badge. */
function scopeLabel(
  scope: QueryScope,
  documents: DocumentRecord[],
  bundles: BundleRecord[],
  archivedBundle?: BundleRecord | null,
): string {
  if (scope.type === 'bundle') {
    const activeBundle = bundles.find((b) => b.bundle_id === scope.bundle_id)
    const isArchived = !activeBundle && archivedBundle?.bundle_id === scope.bundle_id
    const bundle = activeBundle ?? (isArchived ? archivedBundle : undefined)
    const title = bundle ? (isArchived ? `${bundle.title} (archived)` : bundle.title) : 'Working Group'
    const count = bundle?.documents.length ?? 0
    return count > 0 ? `${title} — ${count} document${count !== 1 ? 's' : ''}` : title
  }
  if (scope.type === 'document') {
    const doc = documents.find((d) => d.document_id === scope.document_id)
    return doc?.document_name || doc?.filename || 'Document'
  }
  if (scope.type === 'documents') {
    const docIdSet = new Set(scope.document_ids)
    const names = documents
      .filter((d) => docIdSet.has(d.document_id))
      .map((d) => d.document_name || d.filename)
    if (names.length === 0) {
      const count = scope.document_ids.length
      return `${count} document${count !== 1 ? 's' : ''}`
    }
    // Show names joined by a separator — the badge truncates naturally for long lists.
    return names.join(' · ')
  }
  return 'All documents'
}

/**
 * Full tooltip text for the scope badge — shown on hover for multi-document scopes
 * so the user can see names that are truncated in the badge.
 */
function scopeTooltip(
  scope: QueryScope,
  documents: DocumentRecord[],
): string | undefined {
  if (scope.type === 'documents') {
    const docIdSet = new Set(scope.document_ids)
    const names = documents
      .filter((d) => docIdSet.has(d.document_id))
      .map((d) => d.document_name || d.filename)
    return names.length > 0 ? names.join('\n') : undefined
  }
  return undefined
}

/** Documents visible in the current scope — used to populate the mention popover. */
function documentsInScope(
  scope: QueryScope | null,
  documents: DocumentRecord[],
  bundles: BundleRecord[],
): DocumentRecord[] {
  if (!scope) return documents
  if (scope.type === 'bundle') {
    const bundleDocIds = new Set(
      bundles.find((b) => b.bundle_id === scope.bundle_id)?.documents.map((bd) => bd.document_id) ?? []
    )
    return documents.filter((d) => bundleDocIds.has(d.document_id))
  }
  if (scope.type === 'document') {
    return documents.filter((d) => d.document_id === scope.document_id)
  }
  if (scope.type === 'documents') {
    const ids = new Set(scope.document_ids)
    return documents.filter((d) => ids.has(d.document_id))
  }
  return documents
}

/**
 * Returns the viewport-space pixel position of the character at `position`
 * within `textarea` by mirroring the textarea's layout in a hidden div.
 */
function getCaretCoordinates(textarea: HTMLTextAreaElement, position: number): { x: number; y: number } {
  const computed = window.getComputedStyle(textarea)
  const mirror = document.createElement('div')

  ;[
    'box-sizing', 'width',
    'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
    'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
    'font-family', 'font-size', 'font-weight', 'font-style', 'font-variant',
    'line-height', 'letter-spacing', 'word-spacing', 'tab-size',
  ].forEach((prop) => mirror.style.setProperty(prop, computed.getPropertyValue(prop)))

  mirror.style.position = 'absolute'
  mirror.style.top = '0'
  mirror.style.left = '-9999px'
  mirror.style.visibility = 'hidden'
  mirror.style.whiteSpace = 'pre-wrap'
  mirror.style.overflowWrap = 'break-word'
  mirror.style.overflow = 'hidden'

  // Text content up to the caret
  mirror.textContent = textarea.value.substring(0, position)

  // Marker span at the caret position
  const span = document.createElement('span')
  span.textContent = '\u200b' // zero-width space — gives the span real dimensions
  mirror.appendChild(span)

  document.body.appendChild(mirror)
  const textareaRect = textarea.getBoundingClientRect()
  const x = textareaRect.left + span.offsetLeft - textarea.scrollLeft
  const y = textareaRect.top + span.offsetTop - textarea.scrollTop
  document.body.removeChild(mirror)

  return { x, y }
}

/** Detect an in-progress @mention before the cursor. Returns null when not in mention mode. */
function detectMention(value: string, cursorPos: number): { start: number; filter: string } | null {
  const textBefore = value.slice(0, cursorPos)
  const lastAt = textBefore.lastIndexOf('@')
  if (lastAt === -1) return null
  const fragment = textBefore.slice(lastAt + 1)
  // A space after @ ends the mention
  if (fragment.includes(' ')) return null
  return { start: lastAt, filter: fragment }
}

export function QueryBar({
  documents,
  bundles,
  scope,
  onScopeChange,
  onSend,
  onStop,
  isQuerying,
  mobile = false,
  voiceEnabled = false,
  hasWorkingGroup = false,
  disabled = false,
  activeArchivedBundle = null,
}: QueryBarProps) {
  const [query, setQuery] = useState('')
  const [mentionState, setMentionState] = useState<{ start: number; filter: string; selectedIndex: number; pos: { x: number; y: number } } | null>(null)
  const [mentionedDocIds, setMentionedDocIds] = useState<string[]>([])
  const [mentionLabels, setMentionLabels] = useState<string[]>([])
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const overlayRef = useRef<HTMLDivElement>(null)
  const { pendingInject, clearPendingInject } = useTutorial()

  const [voiceError, setVoiceError] = useState<string | undefined>()

  // Scope IDs for voice keyterm assembly — undefined when scope type doesn't apply.
  const voiceDocumentId = scope?.type === 'document' ? scope.document_id : undefined
  const voiceBundleId = scope?.type === 'bundle' ? scope.bundle_id : undefined
  const voiceDocumentIds = scope?.type === 'documents' ? scope.document_ids : undefined

  // Text already in the box when the user starts a new recording session.
  // Preserved as a prefix so successive takes append rather than replace.
  const voiceBaseRef = useRef('')

  const voice = useVoiceInput({
    documentId: voiceDocumentId,
    bundleId: voiceBundleId,
    documentIds: voiceDocumentIds,
    onInterimTranscript: (text) => {
      const base = voiceBaseRef.current
      setQuery(base ? `${base} ${text}` : text)
    },
    onFinalTranscript: (text) => {
      const base = voiceBaseRef.current
      setQuery(base ? `${base} ${text}` : text)
    },
    onError: (msg) => setVoiceError(msg),
  })

  async function handleVoiceStart() {
    voiceBaseRef.current = query.trim()
    await voice.start()
  }

  const scopedDocs = documentsInScope(scope, documents, bundles)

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

  // Listen for follow-up suggestion clicks — populate the query bar and focus.
  useEffect(() => {
    function handleInject(e: Event) {
      const text = (e as CustomEvent<string>).detail
      if (text) {
        setQuery(text)
        setTimeout(() => textareaRef.current?.focus(), 0)
      }
    }
    window.addEventListener('sip:inject-query', handleInject)
    return () => window.removeEventListener('sip:inject-query', handleInject)
  }, [])

  function handleChange(e: React.ChangeEvent<HTMLTextAreaElement>) {
    const val = e.target.value
    setQuery(val)
    const cursor = e.target.selectionStart ?? val.length
    const mention = detectMention(val, cursor)
    if (mention) {
      // Position after the '@' so the popover aligns with the cursor, not the '@'.
      const pos = textareaRef.current
        ? getCaretCoordinates(textareaRef.current, mention.start + 1)
        : { x: 0, y: 0 }
      setMentionState({ ...mention, selectedIndex: 0, pos })
    } else {
      setMentionState(null)
    }
  }

  function handleMentionSelect(doc: DocumentRecord) {
    if (!mentionState) return
    const label = doc.document_name || doc.filename
    // Replace '@fragment' with the document label
    const before = query.slice(0, mentionState.start)
    const after = query.slice(mentionState.start + 1 + mentionState.filter.length)
    const newQuery = before + '@' + label + ' ' + after
    setQuery(newQuery)
    setMentionState(null)
    setMentionedDocIds((prev) => prev.includes(doc.document_id) ? prev : [...prev, doc.document_id])
    setMentionLabels((prev) => prev.includes(label) ? prev : [...prev, label])
    // Restore focus to textarea
    setTimeout(() => textareaRef.current?.focus(), 0)
  }

  function handleSend() {
    const trimmed = query.trim()
    if (!trimmed || isQuerying || !scope) return

    const documentId = scope.type === 'document' ? scope.document_id : null
    const bundleId = scope.type === 'bundle' ? scope.bundle_id : null
    const documentIds = scope.type === 'documents' ? scope.document_ids : null

    onSend(
      trimmed,
      documentId,
      bundleId,
      true,
      documentIds,
      mentionedDocIds.length > 0 ? mentionedDocIds : null,
    )
    setQuery('')
    setMentionState(null)
    setMentionedDocIds([])
    setMentionLabels([])
    textareaRef.current?.focus()
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Navigate / select / close the mention popover
    if (mentionState) {
      const filteredCount = scopedDocs.filter((doc) => {
        const label = (doc.document_name || doc.filename).toLowerCase()
        return label.includes(mentionState.filter.toLowerCase()) || doc.filename.toLowerCase().includes(mentionState.filter.toLowerCase())
      }).length

      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setMentionState((s) => s ? { ...s, selectedIndex: Math.min(s.selectedIndex + 1, filteredCount - 1) } : null)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setMentionState((s) => s ? { ...s, selectedIndex: Math.max(s.selectedIndex - 1, 0) } : null)
        return
      }
      if (e.key === 'Escape') {
        setMentionState(null)
        return
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault()
        const filtered = scopedDocs.filter((doc) => {
          const label = (doc.document_name || doc.filename).toLowerCase()
          return label.includes(mentionState.filter.toLowerCase()) || doc.filename.toLowerCase().includes(mentionState.filter.toLowerCase())
        })
        if (filtered[mentionState.selectedIndex]) {
          handleMentionSelect(filtered[mentionState.selectedIndex])
        }
        return
      }
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
    if (e.key === 'Escape' && isQuerying) {
      onStop()
    }
  }

  /** Renders query text with @mention tokens coloured blue. */
  function renderHighlighted(text: string): React.ReactNode {
    if (mentionLabels.length === 0) return text
    // Sort longest-first to avoid partial matches on prefix labels.
    const sorted = [...mentionLabels].sort((a, b) => b.length - a.length)
    const escaped = sorted.map((l) => l.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    const pattern = new RegExp(`(@(?:${escaped.join('|')}))`, 'g')
    const parts: React.ReactNode[] = []
    let last = 0
    let match: RegExpExecArray | null
    while ((match = pattern.exec(text)) !== null) {
      if (match.index > last) parts.push(text.slice(last, match.index))
      parts.push(<span key={match.index} className="text-blue-600">{match[0]}</span>)
      last = match.index + match[0].length
    }
    if (last < text.length) parts.push(text.slice(last))
    return parts
  }

  // Quality tier — persisted in localStorage so useConversation can read it.
  const [qualityTier, setQualityTier] = useState<QualityTier>(() => {
    return (localStorage.getItem('sip-quality-tier') as QualityTier) || 'focused'
  })
  function handleTierChange(tier: QualityTier) {
    setQualityTier(tier)
    localStorage.setItem('sip-quality-tier', tier)
  }

  const canSend = !!query.trim() && !isQuerying && scope !== null && !disabled
  const isBundleScope = scope?.type === 'bundle'
  const isDocumentsScope = scope?.type === 'documents'

  const scopeBadgeStyle = 'border-green-200 bg-green-50'
  const scopeIconColor = 'text-green-500'
  const scopeTextColor = 'text-green-700'
  const scopeClearColor = 'text-green-400 hover:text-green-600'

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
            {hasWorkingGroup ? (
              <>
                <p className="text-sm font-medium text-slate-600">Select a scope to begin</p>
                <p className={`mt-0.5 ${mobile ? 'text-sm' : 'text-xs'} text-slate-400`}>
                  Choose a document or working group from the sidebar
                </p>
              </>
            ) : (
              <>
                <p className="text-sm font-medium text-slate-600">Select a working group to begin</p>
                <p className={`mt-0.5 ${mobile ? 'text-sm' : 'text-xs'} text-slate-400`}>
                  Choose a working group from the Documents tab in the sidebar
                </p>
              </>
            )}
          </div>
        </div>
      ) : (
        /* ── Scope selected: show scope badge + textarea + send ── */
        <>
          {/* Textarea + send — wrapper is relative for popover positioning */}
          <div className="relative flex min-h-0 flex-1 items-end gap-2">
            {/* @ mention popover */}
            {mentionState && (
              <DocumentMentionPopover
                documents={scopedDocs}
                filter={mentionState.filter}
                selectedIndex={mentionState.selectedIndex}
                onSelect={handleMentionSelect}
                onClose={() => setMentionState(null)}
                anchorPos={mentionState.pos}
              />
            )}

            {/* Scope badge + textarea in a shared column so they have identical width */}
            <div className="flex h-full min-h-0 min-w-0 flex-1 flex-col">
              {/* Scope badge + tier selector — stacked on mobile, side-by-side on desktop */}
              <div className={`mb-2 flex min-w-0 gap-2 ${mobile ? 'flex-col items-stretch' : 'flex-row items-center'}`}>
                <div
                  className={`flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden rounded-lg border px-2.5 py-1.5 ${scopeBadgeStyle}`}
                  title={scopeTooltip(scope, documents)}
                >
                  {isBundleScope ? (
                    <svg className={`h-3.5 w-3.5 shrink-0 ${scopeIconColor}`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
                    </svg>
                  ) : isDocumentsScope ? (
                    <svg className={`h-3.5 w-3.5 shrink-0 ${scopeIconColor}`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10" />
                    </svg>
                  ) : (
                    <svg className={`h-3.5 w-3.5 shrink-0 ${scopeIconColor}`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
                    </svg>
                  )}
                  <span className={`flex-1 truncate ${mobile ? 'text-sm' : 'text-xs'} font-medium ${scopeTextColor}`}>
                    {scopeLabel(scope, documents, bundles, activeArchivedBundle)}
                  </span>
                  <button
                    onClick={() => onScopeChange(null)}
                    title="Clear scope"
                    className={`shrink-0 rounded p-0.5 transition-colors ${scopeClearColor}`}
                  >
                    <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                    </svg>
                  </button>
                </div>
                <TierSelector value={qualityTier} onChange={handleTierChange} disabled={isQuerying} fullWidth={mobile} />
              </div>

            {/* Textarea wrapper — overlay provides @mention highlighting */}
            <div className="relative h-full flex-1 rounded-xl bg-slate-50 focus-within:bg-white focus-within:ring-2 focus-within:ring-[#6B7A2A]/15">
              {/* Highlight overlay: mirrors textarea layout, pointer-events disabled */}
              <div
                ref={overlayRef}
                aria-hidden
                className="pointer-events-none absolute inset-0 overflow-hidden rounded-xl border border-transparent px-3 py-2 text-sm whitespace-pre-wrap break-words select-none"
              >
                {renderHighlighted(query)}
                {/* trailing newline keeps overlay height in sync with textarea */}
                {'\n'}
              </div>
              <textarea
                ref={textareaRef}
                data-tutorial-id="query-input"
                value={query}
                onChange={handleChange}
                onKeyDown={handleKeyDown}
                onScroll={() => {
                  if (overlayRef.current && textareaRef.current)
                    overlayRef.current.scrollTop = textareaRef.current.scrollTop
                }}
                disabled={isQuerying || disabled}
                placeholder={disabled ? 'This conversation is read-only' : 'Ask a question… type @ to mention a document'}
                className="relative h-full w-full resize-none rounded-xl border border-slate-200 bg-transparent px-3 py-2 text-sm text-transparent caret-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/50 focus:outline-none disabled:opacity-50"
              />
            </div>
            </div>{/* end scope badge + textarea column */}
            <div className="flex flex-col items-end justify-end gap-2 self-end">
              {voiceEnabled && (
                <VoiceMicButton
                  state={voice.state}
                  onStart={handleVoiceStart}
                  onStop={voice.stop}
                  errorMessage={voiceError}
                  disabled={isQuerying || disabled}
                />
              )}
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
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[#6B7A2A] text-white transition-colors hover:bg-[#5a6622] disabled:bg-slate-200 disabled:text-slate-400"
                  title="Send (Enter)"
                >
                  <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 12h14M12 5l7 7-7 7" />
                  </svg>
                </button>
              )}
              {!mobile && (
                <p className="text-xs text-slate-400 whitespace-nowrap">
                  {isQuerying ? 'Esc to stop' : '⏎ send · ⇧⏎ newline'}
                </p>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  )
}
