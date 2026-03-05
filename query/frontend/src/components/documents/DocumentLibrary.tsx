/**
 * Scrollable list of ingested documents in the sidebar.
 *
 * Read-only scope selector: clicking a bundle header or document row calls
 * onScopeChange to scope the next query. The active scope is highlighted.
 *
 * No delete or management buttons — those live in the ingestion app.
 *
 * Layout:
 *   Bundle sections (collapsible): bundle title as header → member docs indented
 *   Ungrouped section: standalone docs at the bottom
 */
import { useState } from 'react'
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
  const [expanded, setExpanded] = useState(true)
  // Master document always first, rest in original order.
  const memberDocs = documents
    .filter((d) => d.bundle_id === bundle.bundle_id)
    .sort((a, b) => {
      if (a.bundle_role === 'master' && b.bundle_role !== 'master') return -1
      if (b.bundle_role === 'master' && a.bundle_role !== 'master') return 1
      return 0
    })
  const isBundleSelected = scope?.type === 'bundle' && scope.bundle_id === bundle.bundle_id
  const isHawaiiBundle = bundle.title.toLowerCase().includes('hawaii')

  return (
    <div className="mb-1">
      {/* Bundle header — chevron toggles expand, rest of row scopes to bundle */}
      <div
        data-tutorial-id={isHawaiiBundle ? 'hawaii-bundle-header' : undefined}
        className={`flex items-center rounded-md ${
          isBundleSelected ? 'bg-amber-50 ring-1 ring-inset ring-amber-200' : 'hover:bg-slate-100'
        }`}
      >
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

        {/* Bundle title: scopes to this bundle */}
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
          <span className="shrink-0 text-xs text-slate-400">({memberDocs.length})</span>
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
              const isDocSelected = scope?.type === 'document' && scope.document_id === doc.document_id
              // When the parent bundle is selected, highlight all member docs in amber
              const isBundleHighlighted = isBundleSelected && !isDocSelected
              return (
                <div key={doc.document_id} className={isBundleHighlighted ? 'rounded-md bg-amber-50/60 ring-1 ring-inset ring-amber-100' : ''}>
                  {roleBadge && (
                    <span className={`ml-2 inline-block rounded px-1 py-0.5 text-[9px] font-bold tracking-wide ${
                      isDocSelected ? 'bg-blue-100 text-blue-700' : roleColor
                    }`}>
                      {roleBadge}
                    </span>
                  )}
                  <DocumentItem
                    doc={doc}
                    isSelected={isDocSelected}
                    onSelect={() => onScopeChange({ type: 'document', document_id: doc.document_id })}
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
      <p className="px-2 pb-1 pt-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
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
