/**
 * Scrollable list of ingested documents in the sidebar.
 */
import type { DocumentRecord } from '@/types/api'
import { DocumentItem } from './DocumentItem'

interface DocumentLibraryProps {
  documents: DocumentRecord[]
  isLoading: boolean
  onDelete: (id: string) => void
}

export function DocumentLibrary({ documents, isLoading, onDelete }: DocumentLibraryProps) {
  return (
    <div className="flex-1 overflow-y-auto px-1">
      <p className="px-2 pb-1 pt-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
        Documents ({documents.length})
      </p>

      {isLoading && documents.length === 0 && (
        <div className="flex items-center gap-2 px-2 py-3 text-xs text-slate-400">
          <div className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-300 border-t-slate-500" />
          Loading…
        </div>
      )}

      {!isLoading && documents.length === 0 && (
        <p className="px-2 py-3 text-xs text-slate-400">No documents yet. Upload a PDF to get started.</p>
      )}

      <div className="space-y-0.5">
        {documents.map((doc) => (
          <DocumentItem key={doc.document_id} doc={doc} onDelete={onDelete} />
        ))}
      </div>
    </div>
  )
}
