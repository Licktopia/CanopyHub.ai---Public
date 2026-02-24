/**
 * Left sidebar: app title, new conversation button, document upload zone,
 * and the document library list.
 */
import type { DocumentRecord, IngestionJob } from '@/types/api'
import type { TemplateDefinition } from '@/hooks/useTemplates'
import { NewConversationButton } from '@/components/conversation/NewConversationButton'
import { DocumentUpload } from '@/components/documents/DocumentUpload'
import { DocumentLibrary } from '@/components/documents/DocumentLibrary'

interface SidebarProps {
  documents: DocumentRecord[]
  isLoadingDocuments: boolean
  ingestionJob: IngestionJob | null
  templates: TemplateDefinition[]
  onUpload: (file: File) => void
  onDelete: (id: string) => void
  onNewConversation: () => void
  isQuerying: boolean
}

export function Sidebar({
  documents,
  isLoadingDocuments,
  ingestionJob,
  onUpload,
  onDelete,
  onNewConversation,
  isQuerying,
}: SidebarProps) {
  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-200 bg-white overflow-hidden">
      {/* App header */}
      <div className="border-b border-slate-100 px-4 py-3">
        <h1 className="text-sm font-bold text-slate-800">SIP Analyzer</h1>
        <p className="text-xs text-slate-400">Environmental law research assistant</p>
      </div>

      {/* New conversation */}
      <div className="px-2 py-2">
        <NewConversationButton onClick={onNewConversation} disabled={isQuerying} />
      </div>

      {/* Upload */}
      <DocumentUpload onUpload={onUpload} ingestionJob={ingestionJob} />

      {/* Document library (scrollable) */}
      <DocumentLibrary
        documents={documents}
        isLoading={isLoadingDocuments}
        onDelete={onDelete}
      />
    </aside>
  )
}
