/**
 * Expandable panel of source cards shown below each assistant answer.
 *
 * Shows only the sources cited in the answer by default. If there are
 * additional retrieved-but-uncited sources, a secondary toggle lets the
 * user expand them for review.
 */
import { useState } from 'react'
import type { SourceChunk } from '@/types/api'
import { SourceCard } from './SourceCard'

interface SourcePanelProps {
  sources: SourceChunk[]
  /** Full retrieval list (pre-filter). Used to surface uncited sources. */
  allSources?: SourceChunk[] // all retrieved, including uncited
}

function ChevronIcon({ open }: { open: boolean }) {
  return (
    <svg
      className={`h-3.5 w-3.5 shrink-0 transition-transform ${open ? 'rotate-90' : ''}`}
      fill="none"
      viewBox="0 0 24 24"
      stroke="currentColor"
    >
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
    </svg>
  )
}

export function SourcePanel({ sources, allSources = [] }: SourcePanelProps) {
  const [open, setOpen] = useState(false)
  const [showUnused, setShowUnused] = useState(false)

  if (sources.length === 0) return null

  // Map chunk_id → allSources index so SourceCard badge numbers (#1, #2 …)
  // match the [Excerpt N] numbering used in the answer text.
  const indexMap = new Map(allSources.map((s, i) => [s.chunk_id, i]))
  const getIndex = (s: SourceChunk) => indexMap.get(s.chunk_id) ?? 0

  // Sources that were retrieved but not cited in the final answer.
  const usedIds = new Set(sources.map((s) => s.chunk_id))
  const unusedSources = allSources.filter((s) => !usedIds.has(s.chunk_id))

  return (
    <div className="mt-3">
      {/* ── Cited sources toggle ── */}
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-700"
      >
        <ChevronIcon open={open} />
        {sources.length} source{sources.length !== 1 ? 's' : ''}
      </button>

      {open && (
        <div className="mt-2 space-y-2">
          {sources.map((source) => (
            <SourceCard key={source.chunk_id} source={source} index={getIndex(source)} />
          ))}

          {/* ── Uncited sources toggle ── */}
          {unusedSources.length > 0 && (
            <div className="pt-1">
              <button
                onClick={() => setShowUnused(!showUnused)}
                className="flex items-center gap-1.5 text-xs text-slate-400 hover:text-slate-600"
              >
                <ChevronIcon open={showUnused} />
                {unusedSources.length} more retrieved, not cited
              </button>

              {showUnused && (
                <div className="mt-2 space-y-2 opacity-60">
                  {unusedSources.map((source) => (
                    <SourceCard key={source.chunk_id} source={source} index={getIndex(source)} />
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
