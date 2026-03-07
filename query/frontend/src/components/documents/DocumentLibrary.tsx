/**
 * Scrollable list of ingested documents in the sidebar.
 *
 * Scope selection:
 *   - Click the bundle header or its checkbox → scope to the entire bundle.
 *   - Click individual document checkboxes → build a multi-doc selection
 *     ({ type: 'documents', document_ids: [...] }).
 *   - Click a standalone (ungrouped) document → single-doc scope (no checkboxes).
 *
 * Bundle checkbox states:
 *   - Checked: bundle is the active scope.
 *   - Indeterminate: some (but not all) member docs are in a multi-doc selection.
 *   - Unchecked: neither.
 *
 * No delete or management buttons — those live in the ingestion app.
 */
import { useRef, useEffect, useState } from 'react'
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import { DocumentItem } from './DocumentItem'
import { useTutorial } from '@/context/TutorialContext'

const BUNDLE_ROLE_BADGES: Record<string, string> = {
  master:     'MASTER',
  appendix:   'APPENDIX',
  supporting: 'SUPPORTING',
}

const BUNDLE_ROLE_COLORS: Record<string, string> = {
  master:     'bg-amber-100 text-amber-700',
  appendix:   'bg-blue-100 text-blue-700',
  supporting: 'bg-purple-100 text-purple-700',
}

interface BundleSectionProps {
  bundle: BundleRecord
  documents: DocumentRecord[]
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope) => void
}

function BundleSection({ bundle, documents, scope, onScopeChange }: BundleSectionProps) {
  const bundleCheckboxRef = useRef<HTMLInputElement>(null)
  const [expanded, setExpanded] = useState(true)

  // Master document always first, rest in original order.
  const memberDocs = documents
    .filter((d) => d.bundle_id === bundle.bundle_id)
    .sort((a, b) => {
      if (a.bundle_role === 'master' && b.bundle_role !== 'master') return -1
      if (b.bundle_role === 'master' && a.bundle_role !== 'master') return 1
      return 0
    })
  const memberIds = memberDocs.map((d) => d.document_id)

  const isBundleSelected = scope?.type === 'bundle' && scope.bundle_id === bundle.bundle_id

  // Multi-doc selection state for this bundle's members
  const checkedIds: string[] =
    scope?.type === 'documents'
      ? scope.document_ids.filter((id) => memberIds.includes(id))
      : []
  const checkedCount = checkedIds.length
  const isIndeterminate = checkedCount > 0 && checkedCount < memberIds.length

  // Sync indeterminate state (can't be set via JSX)
  useEffect(() => {
    if (bundleCheckboxRef.current) {
      bundleCheckboxRef.current.indeterminate = isIndeterminate
    }
  }, [isIndeterminate])

  const isHawaiiBundle = bundle.title.toLowerCase().includes('hawaii')

  function handleDocCheck(docId: string, checked: boolean) {
    // If the current selection belongs to a different bundle, start fresh.
    const currentIds: string[] =
      scope?.type === 'documents'
        ? scope.document_ids.filter((id) => memberIds.includes(id))
        : []

    const newIds = checked
      ? [...new Set([...currentIds, docId])]
      : currentIds.filter((id) => id !== docId)

    // Never leave an empty selection — keep at least one doc or stay in place
    if (newIds.length === 0) return

    onScopeChange({ type: 'documents', document_ids: newIds })
  }

  function handleBundleCheckbox() {
    // Clicking the bundle checkbox always selects the whole bundle
    onScopeChange({ type: 'bundle', bundle_id: bundle.bundle_id })
  }

  const headerBg = isBundleSelected
    ? 'bg-amber-50 ring-1 ring-inset ring-amber-200'
    : checkedCount > 0
    ? 'bg-green-50/60 ring-1 ring-inset ring-green-100'
    : 'hover:bg-slate-100'

  const countLabel = checkedCount > 0 && !isBundleSelected
    ? `(${checkedCount} / ${memberDocs.length})`
    : `(${memberDocs.length})`

  return (
    <div className="mb-1" data-tutorial-id={isHawaiiBundle ? 'hawaii-bundle-header' : undefined}>
      {/* Bundle header row */}
      <div className={`flex items-center rounded-md ${headerBg}`}>
        {/* Bundle checkbox */}
        <input
          ref={bundleCheckboxRef}
          type="checkbox"
          checked={isBundleSelected}
          onChange={handleBundleCheckbox}
          onClick={(e) => e.stopPropagation()}
          title="Select all documents in this bundle"
          className="ml-1.5 h-3.5 w-3.5 shrink-0 accent-amber-500 cursor-pointer"
        />

        {/* Chevron: expand/collapse only */}
        <button
          onClick={() => setExpanded((v) => !v)}
          className="shrink-0 p-1.5 text-slate-400 hover:text-slate-600"
          title={expanded ? 'Collapse' : 'Expand'}
        >
          <svg
            className={`h-3 w-3 transition-transform ${expanded ? 'rotate-90' : ''}`}
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
          </svg>
        </button>

        {/* Bundle title */}
        <button
          onClick={() => onScopeChange({ type: 'bundle', bundle_id: bundle.bundle_id })}
          className="flex min-w-0 flex-1 items-center gap-1.5 py-1.5 pr-2 text-left"
          title={`Scope to: ${bundle.title}`}
        >
          <svg
            className={`h-4 w-4 shrink-0 ${isBundleSelected ? 'text-amber-600' : 'text-amber-500'}`}
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
          </svg>
          <span
            className={`min-w-0 flex-1 truncate text-xs font-semibold ${
              isBundleSelected ? 'text-amber-700' : 'text-slate-700'
            }`}
            title={bundle.title}
          >
            {bundle.title}
          </span>
          <span className={`shrink-0 text-xs ${checkedCount > 0 && !isBundleSelected ? 'text-green-600 font-medium' : 'text-slate-400'}`}>
            {countLabel}
          </span>
        </button>
      </div>

      {/* Member documents */}
      {expanded && (
        <div className="ml-4 space-y-0.5 border-l border-slate-200 pl-2">
          {memberDocs.length === 0 ? (
            <p className="py-1 text-xs text-slate-400 italic">No documents assigned</p>
          ) : (
            memberDocs.map((doc) => {
              const roleBadge = doc.bundle_role ? BUNDLE_ROLE_BADGES[doc.bundle_role] : null
              const roleColor = doc.bundle_role ? BUNDLE_ROLE_COLORS[doc.bundle_role] : ''
              const isChecked = checkedIds.includes(doc.document_id)
              const isBundleHighlighted = isBundleSelected && !isChecked
              return (
                <div key={doc.document_id} className={isBundleHighlighted ? 'rounded-md bg-amber-50/60 ring-1 ring-inset ring-amber-100' : ''}>
                  {roleBadge && (
                    <span className={`ml-2 inline-block rounded px-1 py-0.5 text-[9px] font-bold tracking-wide ${
                      isChecked ? 'bg-green-100 text-green-700' : roleColor
                    }`}>
                      {roleBadge}
                    </span>
                  )}
                  <DocumentItem
                    doc={doc}
                    isChecked={isChecked}
                    onCheck={(checked) => handleDocCheck(doc.document_id, checked)}
                  />
                </div>
              )
            })
          )}
        </div>
      )}
    </div>
  )
}

interface DocumentLibraryProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope) => void
}

export function DocumentLibrary({
  documents,
  bundles,
  isLoading,
  scope,
  onScopeChange,
}: DocumentLibraryProps) {
  const { step } = useTutorial()
  const isTutorialActive = step !== null

  // During the tutorial, only show the Hawaii bundle so it's easy to find.
  const visibleBundles = isTutorialActive
    ? bundles.filter((b) => b.title.toLowerCase().includes('hawaii'))
    : bundles
  const ungrouped = isTutorialActive ? [] : documents.filter((d) => !d.bundle_id)

  return (
    <div data-tutorial-id="document-sidebar" className="flex-1 overflow-y-auto px-1">
      <p className="px-2 pb-1 pt-2 text-sm font-semibold text-center text-slate-500 w-full">
        Search Scope
      </p>

      {isLoading && documents.length === 0 && (
        <div className="flex items-center gap-2 px-2 py-3 text-xs text-slate-400">
          <div className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
          Loading…
        </div>
      )}

      {!isLoading && documents.length === 0 && (
        <p className="px-2 py-3 text-xs text-slate-400">
          No documents yet.
        </p>
      )}

      {/* Bundle sections */}
      {visibleBundles.map((bundle) => (
        <BundleSection
          key={bundle.bundle_id}
          bundle={bundle}
          documents={documents}
          scope={scope}
          onScopeChange={onScopeChange}
        />
      ))}

      {/* Ungrouped documents */}
      {ungrouped.length > 0 && (
        <>
          {bundles.length > 0 && (
            <p className="px-2 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wider text-slate-300">
              Ungrouped
            </p>
          )}
          <div className="space-y-0.5">
            {ungrouped.map((doc) => (
              <DocumentItem
                key={doc.document_id}
                doc={doc}
                isSelected={scope?.type === 'document' && scope.document_id === doc.document_id}
                onSelect={() => onScopeChange({ type: 'document', document_id: doc.document_id })}
              />
            ))}
          </div>
        </>
      )}
    </div>
  )
}
