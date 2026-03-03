/**
 * Left sidebar: app title, new conversation button, and the read-only
 * document library (scope selector only — no upload or management UI).
 *
 * Document upload and bundle management live in the ingestion app
 * (frontend-ingestion/, port 5174). A link at the bottom navigates there.
 */
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import type { TemplateDefinition } from '@/hooks/useTemplates'
import { NewConversationButton } from '@/components/conversation/NewConversationButton'
import { DocumentLibrary } from '@/components/documents/DocumentLibrary'

interface SidebarProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoadingDocuments: boolean
  templates: TemplateDefinition[]
  onNewConversation: () => void
  isQuerying: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope) => void
}

export function Sidebar({
  documents,
  bundles,
  isLoadingDocuments,
  onNewConversation,
  isQuerying,
  scope,
  onScopeChange,
}: SidebarProps) {
  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-200 bg-white overflow-hidden">
      {/* App header */}
      <div className="border-b border-slate-200 px-4 py-4 flex items-center gap-3">
        <img src="/logo.png" alt="SIP Squirrel logo" className="h-20 w-20 object-contain flex-shrink-0" />
        <div>
          <h1 className="text-xl font-extrabold leading-tight tracking-tight">
            <span className="text-[#6B7A2A]">SIP</span>
            <span className="text-[#3D1C02]"> Squirrel</span>
          </h1>
          <p className="text-[10px] font-semibold text-[#8B6347] tracking-widest uppercase mt-0.5">
            Environmental Law Research Assistant
          </p>
        </div>
      </div>

      {/* New conversation */}
      <div className="px-2 py-2">
        <NewConversationButton onClick={onNewConversation} disabled={isQuerying} />
      </div>

      {/* Document library (scrollable, read-only scope selector) */}
      <DocumentLibrary
        documents={documents}
        bundles={bundles}
        isLoading={isLoadingDocuments}
        scope={scope}
        onScopeChange={onScopeChange}
      />

      {/* Footer: link to ingestion app + version */}
      <div className="border-t border-slate-100 px-3 py-2 flex items-center justify-between">
        <a
          href="http://localhost:5174"
          target="_blank"
          rel="noreferrer"
          className="flex items-center gap-1 text-[10px] font-medium text-slate-400 hover:text-blue-600 transition-colors"
          title="Open Document Manager"
        >
          <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v12m0 0l-3-3m3 3l3-3M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2" />
          </svg>
          Manage Documents
          <svg className="h-2.5 w-2.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" />
          </svg>
        </a>
        <span className="text-[9px] text-slate-300 select-none">v0.0.0</span>
      </div>
    </aside>
  )
}
