/**
 * Dialog for exporting a conversation to PDF, DOCX, or JSON.
 *
 * Props:
 *   conversationId  — the ID to export
 *   hasSummary      — if true, "Include summary" is pre-ticked
 *   onClose         — close the dialog without exporting
 */
import { useState } from 'react'
import { downloadConversation } from '@/api/conversations'

type ExportFormat = 'json' | 'pdf' | 'docx'

interface ExportDialogProps {
  conversationId: string
  hasSummary: boolean
  onClose: () => void
}

const FORMAT_OPTIONS: { value: ExportFormat; label: string; description: string }[] = [
  { value: 'json', label: 'JSON', description: 'Machine-readable, re-importable' },
  { value: 'pdf', label: 'PDF', description: 'Formatted for printing or sharing' },
  { value: 'docx', label: 'Word', description: 'Editable in Microsoft Word' },
]

export function ExportDialog({ conversationId, hasSummary, onClose }: ExportDialogProps) {
  const [format, setFormat] = useState<ExportFormat>('json')
  const [includeSummary, setIncludeSummary] = useState(hasSummary)
  const [isDownloading, setIsDownloading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleDownload() {
    setIsDownloading(true)
    setError(null)
    try {
      await downloadConversation(conversationId, format, includeSummary)
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Download failed')
    } finally {
      setIsDownloading(false)
    }
  }

  return (
    <>
      {/* Backdrop */}
      <div
        className="fixed inset-0 z-50 bg-black/40"
        onClick={onClose}
      />

      {/* Dialog */}
      <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
        <div
          className="w-full max-w-sm rounded-xl border border-slate-200 bg-white shadow-xl"
          onClick={(e) => e.stopPropagation()}
        >
          {/* Header */}
          <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
            <h2 className="text-sm font-semibold text-slate-800">Export conversation</h2>
            <button
              onClick={onClose}
              className="flex h-6 w-6 items-center justify-center rounded-full text-slate-400 hover:bg-slate-100 hover:text-slate-600 transition-colors"
            >
              <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>

          {/* Body */}
          <div className="px-5 py-4 space-y-4">
            {/* Format selector */}
            <div>
              <p className="mb-2 text-xs font-medium text-slate-600">Format</p>
              <div className="space-y-2">
                {FORMAT_OPTIONS.map((opt) => (
                  <label
                    key={opt.value}
                    className={`flex cursor-pointer items-center gap-3 rounded-lg border px-3 py-2.5 transition-colors ${
                      format === opt.value
                        ? 'border-[#6B7A2A] bg-[#6B7A2A]/5'
                        : 'border-slate-200 hover:border-slate-300 hover:bg-slate-50'
                    }`}
                  >
                    <input
                      type="radio"
                      name="format"
                      value={opt.value}
                      checked={format === opt.value}
                      onChange={() => setFormat(opt.value)}
                      className="accent-[#6B7A2A]"
                    />
                    <div>
                      <p className="text-xs font-medium text-slate-700">{opt.label}</p>
                      <p className="text-[10px] text-slate-400">{opt.description}</p>
                    </div>
                  </label>
                ))}
              </div>
            </div>

            {/* Include summary checkbox */}
            <label className="flex cursor-pointer items-start gap-3">
              <input
                type="checkbox"
                checked={includeSummary}
                onChange={(e) => setIncludeSummary(e.target.checked)}
                className="mt-0.5 accent-[#6B7A2A]"
              />
              <div>
                <p className="text-xs font-medium text-slate-700">Include AI summary</p>
                <p className="text-[10px] text-slate-400">
                  {hasSummary
                    ? 'Summary already generated — will be included.'
                    : 'Generate a summary before exporting (adds ~2 seconds).'}
                </p>
              </div>
            </label>

            {/* Error */}
            {error && (
              <p className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-600">{error}</p>
            )}
          </div>

          {/* Footer */}
          <div className="flex items-center justify-end gap-2 border-t border-slate-100 px-5 py-3">
            <button
              onClick={onClose}
              className="rounded-md px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-100 transition-colors"
            >
              Cancel
            </button>
            <button
              onClick={() => void handleDownload()}
              disabled={isDownloading}
              className="flex items-center gap-1.5 rounded-md bg-[#6B7A2A] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#5a6622] disabled:opacity-60 transition-colors"
            >
              {isDownloading ? (
                <>
                  <span className="h-3 w-3 animate-spin rounded-full border-2 border-white/30 border-t-white" />
                  Downloading…
                </>
              ) : (
                <>
                  <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                  </svg>
                  Download
                </>
              )}
            </button>
          </div>
        </div>
      </div>
    </>
  )
}
