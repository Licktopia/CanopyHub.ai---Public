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

      {/* Document library (scrollable) */}
      <DocumentLibrary
        documents={documents}
        isLoading={isLoadingDocuments}
        onDelete={onDelete}
      />
    </aside>
  )
}
