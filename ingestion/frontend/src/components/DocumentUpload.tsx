/**
 * Upload zone + live job queue.
 *
 * The upload zone is always visible so new files can be added while jobs run.
 * Below it, each active or recently completed job gets its own progress row.
 * Completed and failed jobs show a dismiss button; in-progress jobs do not.
 */
import { useRef, useState } from 'react'
import { cn } from '@/lib/utils'
import type { IngestionJob, IngestionJobStatus } from '@/types/api'

interface DocumentUploadProps {
  onUpload: (file: File) => void
  jobs: Map<string, IngestionJob>
  onDismiss: (jobId: string) => void
  onCancel: (jobId: string) => Promise<void>
  onRetry: (jobId: string) => Promise<void>
  activeJobCount: number
}

const MAX_ACTIVE_JOBS = 5

// ── Style maps ────────────────────────────────────────────────────────────────

const ROW_COLORS: Record<IngestionJobStatus, string> = {
  sending:   'border-slate-200  bg-slate-50',
  queued:    'border-slate-200  bg-slate-50',
  parsing:   'border-blue-200   bg-blue-50',
  chunking:  'border-blue-200   bg-blue-50',
  embedding: 'border-violet-200 bg-violet-50',
  storing:   'border-green-200  bg-green-50',
  complete:  'border-green-200  bg-green-50',
  error:     'border-red-200    bg-red-50',
}
const BAR_COLORS: Record<IngestionJobStatus, string> = {
  sending:   'bg-slate-400',
  queued:    'bg-slate-400',
  parsing:   'bg-blue-500',
  chunking:  'bg-blue-500',
  embedding: 'bg-violet-500',
  storing:   'bg-green-500',
  complete:  'bg-green-500',
  error:     'bg-red-500',
}
const TEXT_COLORS: Record<IngestionJobStatus, string> = {
  sending:   'text-slate-600',
  queued:    'text-slate-600',
  parsing:   'text-blue-700',
  chunking:  'text-blue-700',
  embedding: 'text-violet-700',
  storing:   'text-green-700',
  complete:  'text-green-700',
  error:     'text-red-700',
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function formatTime(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`
  const m = Math.floor(seconds / 60)
  const s = Math.round(seconds % 60)
  return `${m}m ${s.toString().padStart(2, '0')}s`
}

function isTerminal(status: IngestionJobStatus): boolean {
  return status === 'complete' || status === 'error'
}

function isSpinning(status: IngestionJobStatus): boolean {
  return status === 'sending' || (!isTerminal(status) && status !== 'queued')
}

// ── Job row ───────────────────────────────────────────────────────────────────

function JobRow({
  job,
  onDismiss,
  onCancel,
  onRetry,
}: {
  job: IngestionJob
  onDismiss: () => void
  onCancel: () => void
  onRetry: () => void
}) {
  const [actionPending, setActionPending] = useState(false)
  const { status, stage_label, progress, total, elapsed_seconds, filename, error } = job
  const pct = total > 0 ? Math.round((progress / total) * 100) : null
  const eta =
    total > 0 && progress > 0 && elapsed_seconds > 10
      ? Math.round((elapsed_seconds * (total - progress)) / progress)
      : null
  const displayLabel = stage_label === 'Starting' ? 'Worker initializing…' : stage_label
  const terminal = isTerminal(status)
  const spinning = isSpinning(status)
  const canCancel = !terminal && status !== 'sending'
  const canRetry = status === 'error'

  const handleCancel = async () => {
    setActionPending(true)
    try { await onCancel() } finally { setActionPending(false) }
  }
  const handleRetry = async () => {
    setActionPending(true)
    try { await onRetry() } finally { setActionPending(false) }
  }

  return (
    <div className={cn('rounded-xl border px-4 py-3', ROW_COLORS[status])}>
      {/* Top row: icon + filename + stage + dismiss */}
      <div className="flex items-center gap-2">
        {/* Status icon */}
        {spinning ? (
          <div className={cn('h-3 w-3 shrink-0 animate-spin rounded-full border-2 border-t-transparent', BAR_COLORS[status])} />
        ) : status === 'complete' ? (
          <svg className="h-3.5 w-3.5 shrink-0 text-green-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M5 13l4 4L19 7" />
          </svg>
        ) : status === 'queued' ? (
          <div className="h-3 w-3 shrink-0 rounded-full border-2 border-slate-400" />
        ) : (
          <svg className="h-3.5 w-3.5 shrink-0 text-red-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M6 18L18 6M6 6l12 12" />
          </svg>
        )}

        {/* Filename */}
        <p
          className={cn('min-w-0 flex-1 truncate text-xs font-medium', TEXT_COLORS[status])}
          title={filename}
        >
          {filename}
        </p>

        {/* Stage label */}
        <p className={cn('shrink-0 text-xs', TEXT_COLORS[status], 'opacity-75')}>
          {error ? error : displayLabel}
        </p>

        {/* Action buttons */}
        {canCancel && (
          <button
            onClick={handleCancel}
            disabled={actionPending}
            className="ml-1 shrink-0 rounded p-0.5 text-slate-400 transition-colors hover:bg-red-100 hover:text-red-600 disabled:opacity-50"
            title="Cancel"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        )}
        {canRetry && (
          <button
            onClick={handleRetry}
            disabled={actionPending}
            className="ml-1 shrink-0 rounded p-0.5 text-red-400 transition-colors hover:bg-amber-100 hover:text-amber-600 disabled:opacity-50"
            title="Retry"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
          </button>
        )}
        {terminal && (
          <button
            onClick={onDismiss}
            className={cn(
              'ml-1 shrink-0 rounded p-0.5 transition-colors',
              status === 'complete'
                ? 'text-green-500 hover:bg-green-100 hover:text-green-700'
                : 'text-red-400 hover:bg-red-100 hover:text-red-600',
            )}
            title="Dismiss"
          >
            <svg className="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        )}
      </div>

      {/* Progress bar — only when actively processing */}
      {!terminal && status !== 'queued' && (
        <>
          <div className="my-2 h-1.5 w-full overflow-hidden rounded-full bg-white/60">
            {pct !== null ? (
              <div
                className={cn('h-full rounded-full transition-all duration-500', BAR_COLORS[status])}
                style={{ width: `${pct}%` }}
              />
            ) : (
              <div className={cn('h-full w-1/3 animate-[indeterminate_1.5s_ease-in-out_infinite] rounded-full', BAR_COLORS[status])} />
            )}
          </div>
          <div className={cn('flex justify-between text-xs tabular-nums', TEXT_COLORS[status], 'opacity-75')}>
            <span>{formatTime(elapsed_seconds)} elapsed</span>
            <span>
              {pct !== null ? `${pct}%` : ''}
              {eta !== null ? ` · ~${formatTime(eta)} left` : ''}
            </span>
          </div>
        </>
      )}
    </div>
  )
}

// ── Main component ────────────────────────────────────────────────────────────

export function DocumentUpload({ onUpload, jobs, onDismiss, onCancel, onRetry, activeJobCount }: DocumentUploadProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [isDragging, setIsDragging] = useState(false)

  const queueFull = activeJobCount >= MAX_ACTIVE_JOBS

  function handleFiles(files: FileList | null) {
    if (!files || files.length === 0) return
    const accepted = [...files].filter(f => {
      const name = f.name.toLowerCase()
      return name.endsWith('.pdf') || name.endsWith('.xlsx')
    })
    if (accepted.length === 0) {
      alert('Only PDF (.pdf) and Excel (.xlsx) files are accepted.')
      return
    }
    if (accepted.length !== files.length) {
      alert(`${files.length - accepted.length} unsupported file(s) skipped.`)
    }
    for (const file of accepted) {
      onUpload(file)
    }
    // Reset input so the same file can be re-selected if needed
    if (inputRef.current) inputRef.current.value = ''
  }

  const sortedJobs = [...jobs.values()].sort((a, b) => {
    const t1 = a.started_at ? new Date(a.started_at).getTime() : 0
    const t2 = b.started_at ? new Date(b.started_at).getTime() : 0
    return t1 - t2  // oldest first
  })

  return (
    <div className="space-y-2">
      {/* Upload zone */}
      <input
        ref={inputRef}
        type="file"
        accept=".pdf,application/pdf,.xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        multiple
        className="hidden"
        onChange={e => handleFiles(e.target.files)}
      />
      <button
        onClick={() => !queueFull && inputRef.current?.click()}
        onDragOver={e => { e.preventDefault(); if (!queueFull) setIsDragging(true) }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={e => {
          e.preventDefault()
          setIsDragging(false)
          if (!queueFull) handleFiles(e.dataTransfer.files)
        }}
        disabled={queueFull}
        className={cn(
          'flex w-full flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed py-5 text-center transition-colors',
          queueFull
            ? 'cursor-not-allowed border-slate-200 bg-slate-50 opacity-60'
            : isDragging
              ? 'border-blue-400 bg-blue-50'
              : 'border-slate-300 bg-slate-50 hover:border-slate-400 hover:bg-slate-100',
        )}
      >
        {queueFull ? (
          <>
            <svg className="h-6 w-6 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            <span className="text-sm font-medium text-slate-500">Queue full — wait for a job to complete</span>
          </>
        ) : (
          <>
            <svg className="h-7 w-7 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 4v12m0 0l-3-3m3 3l3-3M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2" />
            </svg>
            <span className="text-sm font-medium text-slate-600">Upload {activeJobCount > 0 ? 'files' : 'PDF or Excel'}</span>
            <span className="text-xs text-slate-400">
              Click or drag &amp; drop · PDF or .xlsx · multiple files OK
              {activeJobCount > 0 && (
                <span className="ml-1 text-slate-400">· {activeJobCount}/{MAX_ACTIVE_JOBS} slots used</span>
              )}
            </span>
          </>
        )}
      </button>

      {/* Job queue */}
      {sortedJobs.length > 0 && (
        <div className="space-y-1.5">
          {sortedJobs.map(job => (
            <JobRow
              key={job.job_id}
              job={job}
              onDismiss={() => onDismiss(job.job_id)}
              onCancel={() => onCancel(job.job_id)}
              onRetry={() => onRetry(job.job_id)}
            />
          ))}
        </div>
      )}
    </div>
  )
}
