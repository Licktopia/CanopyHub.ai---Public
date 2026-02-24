/**
 * Expandable panel of source cards shown below each assistant answer.
 * Starts collapsed to avoid crowding the conversation view.
 */
import { useState } from 'react'
import type { SourceChunk } from '@/types/api'
import { SourceCard } from './SourceCard'

interface SourcePanelProps {
  sources: SourceChunk[]
}

export function SourcePanel({ sources }: SourcePanelProps) {
  const [open, setOpen] = useState(true)

  if (sources.length === 0) return null

  return (
    <div className="mt-3">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-700"
      >
        <svg
          className={`h-3.5 w-3.5 transition-transform ${open ? 'rotate-90' : ''}`}
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
        </svg>
        {sources.length} source{sources.length !== 1 ? 's' : ''}
      </button>

      {open && (
        <div className="mt-2 space-y-2">
          {sources.map((source, i) => (
            <SourceCard key={source.chunk_id} source={source} index={i} />
          ))}
        </div>
      )}
    </div>
  )
}
