/**
 * Drag-and-drop / click file upload zone.
 *
 * When ingesting, shows a live progress panel with stage label,
 * animated progress bar, elapsed time, and ETA.
 */
import { useRef, useState } from 'react'
import { cn } from '@/lib/utils'
import type { IngestionJob } from '@/types/api'

interface DocumentUploadProps {
  onUpload: (file: File) => void
  ingestionJob: IngestionJob | null
  isFileSending: boolean
}

function formatTime(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  return `${m}m ${s.toString().padStart(2, '0')}s`
}

const STATUS_COLORS: Record<string, string> = {
  queued:    'border-slate-200  bg-slate-50',
  parsing:   'border-blue-200   bg-blue-50',
  chunking:  'border-blue-200   bg-blue-50',
  embedding: 'border-violet-200 bg-violet-50',
  storing:   'border-green-200  bg-green-50',
  complete:  'border-green-200  bg-green-50',
  error:     'border-red-200    bg-red-50',
}
const BAR_COLORS: Record<string, string> = {
  queued:    'bg-slate-400',
  parsing:   'bg-blue-500',
  chunking:  'bg-blue-500',
  embedding: 'bg-violet-500',
  storing:   'bg-green-500',
  complete:  'bg-green-500',
  error:     'bg-red-500',
}
const TEXT_COLORS: Record<string, string> = {
  queued:    'text-slate-600',
  parsing:   'text-blue-700',
  chunking:  'text-blue-700',
  embedding: 'text-violet-700',
  storing:   'text-green-700',
  complete:  'text-green-700',
  error:     'text-red-700',
}

export function DocumentUpload({ onUpload, ingestionJob, isFileSending }: DocumentUploadProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [isDragging, setIsDragging] = useState(false)

  const isActive =
    isFileSending ||
    (ingestionJob !== null &&
      ingestionJob.status !== 'complete' &&
      ingestionJob.status !== 'error')

  function handleFiles(files: FileList | null) {
    const file = files?.[0]
    if (!file) return
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      alert('Only PDF files are accepted.')
      return
    }
    onUpload(file)
  }

  if (isFileSending) {
    return (
      <div className={cn('rounded-xl border p-4', STATUS_COLORS.queued)}>
        <div className="mb-1 flex items-center gap-2">
          <div className={cn('h-3 w-3 shrink-0 animate-spin rounded-full border-2 border-t-transparent', BAR_COLORS.queued)} />
          <p className={cn('text-sm font-medium', TEXT_COLORS.queued)}>Sending file to server…</p>
        </div>
        <div className="my-2 h-1.5 w-full overflow-hidden rounded-full bg-white/60">
          <div className={cn('h-full w-1/3 animate-[indeterminate_1.5s_ease-in-out_infinite] rounded-full', BAR_COLORS.queued)} />
        </div>
      </div>
    )
  }

  if (isActive && ingestionJob) {
    const { status, stage_label, progress, total, elapsed_seconds, filename } = ingestionJob
    const displayLabel =
      stage_label === 'Starting' ? 'Worker initializing…' : stage_label
    const pct = total > 0 ? Math.round((progress / total) * 100) : null
    const eta =
      total > 0 && progress > 0 && elapsed_seconds > 10
        ? Math.round((elapsed_seconds * (total - progress)) / progress)
        : null

    const containerCls = STATUS_COLORS[status] ?? STATUS_COLORS.parsing
    const barCls = BAR_COLORS[status] ?? BAR_COLORS.parsing
    const textCls = TEXT_COLORS[status] ?? TEXT_COLORS.parsing

    return (
      <div className={cn('rounded-xl border p-4', containerCls)}>
        <div className="mb-1 flex items-center gap-2">
          <div className={cn('h-3 w-3 shrink-0 animate-spin rounded-full border-2 border-t-transparent', barCls)} />
          <p className={cn('text-sm font-medium', textCls)}>{displayLabel}</p>
          <p className="ml-auto truncate text-xs text-slate-400 max-w-[200px]" title={filename}>{filename}</p>
        </div>

        <div className="my-2 h-1.5 w-full overflow-hidden rounded-full bg-white/60">
          {pct !== null ? (
            <div
              className={cn('h-full rounded-full transition-all duration-500', barCls)}
              style={{ width: `${pct}%` }}
            />
          ) : (
            <div className={cn('h-full w-1/3 animate-[indeterminate_1.5s_ease-in-out_infinite] rounded-full', barCls)} />
          )}
        </div>

        <div className={cn('flex justify-between text-xs tabular-nums', textCls, 'opacity-75')}>
          <span>{formatTime(elapsed_seconds)} elapsed</span>
          <span>
            {pct !== null ? `${pct}%` : ''}
            {eta !== null ? ` · ~${formatTime(eta)} left` : ''}
          </span>
        </div>
      </div>
    )
  }

  return (
    <>
      <input
        ref={inputRef}
        type="file"
        accept=".pdf"
        className="hidden"
        onChange={(e) => handleFiles(e.target.files)}
      />
      <button
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setIsDragging(true) }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(e) => {
          e.preventDefault()
          setIsDragging(false)
          handleFiles(e.dataTransfer.files)
        }}
        className={cn(
          'flex w-full flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed py-8 text-center transition-colors',
          isDragging
            ? 'border-blue-400 bg-blue-50'
            : 'border-slate-300 bg-slate-50 hover:border-slate-400 hover:bg-slate-100',
        )}
      >
        <svg className="h-8 w-8 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 4v12m0 0l-3-3m3 3l3-3M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2" />
        </svg>
        <span className="text-sm font-medium text-slate-600">Upload PDF</span>
        <span className="text-xs text-slate-400">Click or drag &amp; drop</span>
      </button>
    </>
  )
}
