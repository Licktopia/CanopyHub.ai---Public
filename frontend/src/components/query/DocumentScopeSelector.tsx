/**
 * Dropdown to scope a query to "All documents" or a specific document.
 */
import type { DocumentRecord } from '@/types/api'

interface DocumentScopeSelectorProps {
  documents: DocumentRecord[]
  selectedId: string | null
  onChange: (id: string | null) => void
  disabled?: boolean
}

export function DocumentScopeSelector({ documents, selectedId, onChange, disabled }: DocumentScopeSelectorProps) {
  return (
    <div className="flex items-center gap-2">
      <label className="shrink-0 text-xs font-medium text-slate-500">Scope</label>
      <select
        value={selectedId ?? ''}
        onChange={(e) => onChange(e.target.value || null)}
        disabled={disabled}
        className="flex-1 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
      >
        <option value="">All documents</option>
        {documents.map((doc) => (
          <option key={doc.document_id} value={doc.document_id}>
            {doc.filename}
          </option>
        ))}
      </select>
    </div>
  )
}
