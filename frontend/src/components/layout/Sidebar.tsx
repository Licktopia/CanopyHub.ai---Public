/**
 * Left sidebar: app title, new conversation button, document upload zone,
 * bundle manager button, and the document library list.
 */
import { useState } from 'react'
import type { AssignDocumentRequest, BundleRecord, DocumentRecord, IngestionJob, QueryScope } from '@/types/api'
import type { TemplateDefinition } from '@/hooks/useTemplates'
import { NewConversationButton } from '@/components/conversation/NewConversationButton'
import { DocumentUpload } from '@/components/documents/DocumentUpload'
import { DocumentLibrary } from '@/components/documents/DocumentLibrary'
import { BundleManager } from '@/components/documents/BundleManager'

interface SidebarProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoadingDocuments: boolean
  ingestionJob: IngestionJob | null
  templates: TemplateDefinition[]
  onUpload: (file: File) => void
  onDelete: (id: string) => void
  onNewConversation: () => void
  onCreateBundle: (title: string) => Promise<BundleRecord>
  onDeleteBundle: (bundleId: string, deleteDocuments: boolean) => Promise<void>
  onAssignToBundle: (documentId: string, req: AssignDocumentRequest) => Promise<void>
  onRemoveFromBundle: (documentId: string) => Promise<void>
  isQuerying: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope) => void
}

export function Sidebar({
  documents,
  bundles,
  isLoadingDocuments,
  ingestionJob,
  onUpload,
  onDelete,
  onNewConversation,
  onCreateBundle,
  onDeleteBundle,
  onAssignToBundle,
  onRemoveFromBundle,
  isQuerying,
  scope,
  onScopeChange,
}: SidebarProps) {
  const [showBundleManager, setShowBundleManager] = useState(false)

  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-200 bg-white overflow-hidden">
      {/* App header */}
      <div className="border-b border-slate-200 px-4 py-4 flex items-center gap-3">
        <img src="/logo.png" alt="SIP Squirrel logo" className="h-14 w-14 object-contain flex-shrink-0" />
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

      {/* Upload */}
      <DocumentUpload onUpload={onUpload} ingestionJob={ingestionJob} />

      {/* Bundle manager button */}
      <div className="px-3 pb-2">
        <button
          onClick={() => setShowBundleManager(true)}
          className="flex w-full items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium text-slate-600 hover:border-amber-300 hover:bg-amber-50 hover:text-amber-700 transition-colors"
        >
          <svg className="h-4 w-4 text-amber-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
          </svg>
          Manage Bundles
          {bundles.length > 0 && (
            <span className="ml-auto rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700">
              {bundles.length}
            </span>
          )}
        </button>
      </div>

      {/* Document library (scrollable) */}
      <DocumentLibrary
        documents={documents}
        bundles={bundles}
        isLoading={isLoadingDocuments}
        scope={scope}
        onScopeChange={onScopeChange}
        onDelete={onDelete}
        onRemoveFromBundle={onRemoveFromBundle}
      />

      {/* Version */}
      <div className="px-3 py-2 border-t border-slate-100">
        <span className="text-[9px] text-slate-300 select-none">v0.0.0</span>
      </div>

      {/* Bundle Manager modal */}
      {showBundleManager && (
        <BundleManager
          documents={documents}
          bundles={bundles}
          onClose={() => setShowBundleManager(false)}
          onCreateBundle={onCreateBundle}
          onDeleteBundle={onDeleteBundle}
          onAssignToBundle={onAssignToBundle}
          onRemoveFromBundle={onRemoveFromBundle}
        />
      )}
    </aside>
  )
}
