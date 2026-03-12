/**
 * Left sidebar: app title and the read-only document library (scope selector only).
 *
 * Document upload and bundle management live in the ingestion app
 * (frontend-ingestion/, port 5174). A link at the bottom navigates there.
 */
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import { DocumentLibrary } from '@/components/documents/DocumentLibrary'
import { useConfig } from '@/context/ConfigContext'

interface SidebarProps {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoadingDocuments: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onStartTutorial: () => void
  /** When provided (mobile drawer), renders a close button in the header. */
  onClose?: () => void
}

export function Sidebar({
  documents,
  bundles,
  isLoadingDocuments,
  scope,
  onScopeChange,
  onStartTutorial,
  onClose,
}: SidebarProps) {
  const { version } = useConfig()
  return (
    <aside className="flex h-full w-full flex-col border-r border-slate-200 bg-[#faf8f4] overflow-hidden">
      {/* App header */}
      <div className="border-b border-slate-200/70 px-4 py-4 flex items-center gap-3">
        <img src="/logo.png" alt="SIP Squirrel logo" className="h-20 w-20 object-contain flex-shrink-0 mix-blend-multiply" />
        <div className="flex-1 min-w-0">
          <h1 className="font-lora text-xl font-bold leading-tight">
            <span className="text-[#6B7A2A]">SIP</span>
            <span className="text-[#3D1C02]"> Squirrel</span>
          </h1>
          <p className="text-[10px] font-semibold text-[#8B6347] tracking-widest uppercase mt-0.5">
            Environmental Law Research Assistant
          </p>
        </div>
        {onClose ? (
          <button
            onClick={onClose}
            title="Close"
            className="shrink-0 flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-slate-400 hover:border-slate-400 hover:text-slate-600 transition-colors"
            aria-label="Close document library"
          >
            <svg className="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        ) : (
          <button
            onClick={onStartTutorial}
            title="Start tutorial"
            className="shrink-0 flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 text-xs font-bold text-slate-400 hover:border-blue-400 hover:text-blue-500 transition-colors"
          >
            ?
          </button>
        )}
      </div>

      {/* Document library (scrollable, read-only scope selector) */}
      <DocumentLibrary
        documents={documents}
        bundles={bundles}
        isLoading={isLoadingDocuments}
        scope={scope}
        onScopeChange={onScopeChange}
      />

      {/* Footer: version */}
      <div className="border-t border-slate-100 px-3 py-2 flex items-center justify-end">
        <span className="text-[9px] text-slate-300 select-none">{version ? `v${version}` : ''}</span>
      </div>
    </aside>
  )
}
