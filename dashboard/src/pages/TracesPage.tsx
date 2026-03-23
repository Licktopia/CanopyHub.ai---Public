import { useEffect, useState, useCallback } from 'react'
import { fetchRecentTraces, fetchTraceDetail } from '@/api/analytics'
import type { RecentTrace, TraceDetail, TraceFilters, RetrievalEvent } from '@/api/analytics'
import { ObservationTree } from '@/components/ObservationTree'

interface Props {
  days: number
  tier?: string
}

const TIER_COLORS: Record<string, string> = {
  deep: 'bg-purple-100 text-purple-700',
  analytical: 'bg-blue-100 text-blue-700',
  focused: 'bg-green-100 text-green-700',
  quick: 'bg-yellow-100 text-yellow-700',
}

const PAGE_SIZE = 20

const QUICK_RANGES = [
  { label: '5m', minutes: 5 },
  { label: '15m', minutes: 15 },
  { label: '30m', minutes: 30 },
  { label: '1h', minutes: 60 },
  { label: '3h', minutes: 180 },
  { label: '6h', minutes: 360 },
  { label: '12h', minutes: 720 },
  { label: '24h', minutes: 1440 },
]

export function TracesPage({ days: _days, tier }: Props) {
  const [traces, setTraces] = useState<RecentTrace[]>([])
  const [selectedTrace, setSelectedTrace] = useState<TraceDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [hasMore, setHasMore] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Filters
  const [traceIdInput, setTraceIdInput] = useState('')
  const [userIdFilter, setUserIdFilter] = useState('')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [activeQuickRange, setActiveQuickRange] = useState<number | null>(null)

  const buildFilters = useCallback((): TraceFilters => {
    const f: TraceFilters = {}
    if (startDate) f.startDate = startDate
    if (endDate) f.endDate = endDate
    if (userIdFilter.trim()) f.userId = userIdFilter.trim()
    return f
  }, [startDate, endDate, userIdFilter])

  const refresh = useCallback(() => {
    setLoading(true)
    setError(null)
    setHasMore(true)
    fetchRecentTraces(PAGE_SIZE, tier, 0, buildFilters())
      .then((data) => {
        setTraces(data)
        setHasMore(data.length >= PAGE_SIZE)
      })
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [tier, buildFilters])

  function loadMore() {
    setLoadingMore(true)
    fetchRecentTraces(PAGE_SIZE, tier, traces.length, buildFilters())
      .then((data) => {
        setTraces((prev) => [...prev, ...data])
        setHasMore(data.length >= PAGE_SIZE)
      })
      .catch((e) => setError(e.message ?? 'Failed to load more'))
      .finally(() => setLoadingMore(false))
  }

  function applyQuickRange(minutes: number) {
    const now = new Date()
    const start = new Date(now.getTime() - minutes * 60_000)
    setStartDate(start.toISOString().slice(0, 16))
    setEndDate('')
    setActiveQuickRange(minutes)
  }

  function clearFilters() {
    setStartDate('')
    setEndDate('')
    setUserIdFilter('')
    setTraceIdInput('')
    setActiveQuickRange(null)
  }

  async function lookupTrace() {
    const id = traceIdInput.trim()
    if (!id) return
    setDetailLoading(true)
    setError(null)
    try {
      const detail = await fetchTraceDetail(id)
      setSelectedTrace(detail)
    } catch {
      setError(`Trace "${id}" not found`)
    } finally {
      setDetailLoading(false)
    }
  }

  useEffect(() => {
    refresh()
  }, [tier, refresh])

  async function selectTrace(traceId: string) {
    setDetailLoading(true)
    setError(null)
    try {
      const detail = await fetchTraceDetail(traceId)
      setSelectedTrace(detail)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Trace not found')
      setSelectedTrace(null)
    } finally {
      setDetailLoading(false)
    }
  }

  if (loading && traces.length === 0) return <div className="text-gray-500 py-8 text-center">Loading recent queries...</div>

  return (
    <div className="space-y-6">
      {error && <div className="text-red-600 text-sm">{error}</div>}

      {selectedTrace && (
        <div>
          <button
            onClick={() => setSelectedTrace(null)}
            className="text-sm text-[#6B7A2A] hover:underline mb-3"
          >
            &larr; Back to list
          </button>
          <TraceDetailView trace={selectedTrace} />
        </div>
      )}

      {!selectedTrace && (
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          {/* Filters bar */}
          <div className="space-y-3 mb-4">
            {/* Row 1: Trace lookup + User ID */}
            <div className="flex flex-wrap gap-2 items-end">
              <div className="flex gap-1">
                <input
                  type="text"
                  placeholder="Trace ID"
                  value={traceIdInput}
                  onChange={(e) => setTraceIdInput(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && lookupTrace()}
                  className="text-sm border border-gray-300 rounded-md px-2 py-1 w-48"
                />
                <button
                  onClick={lookupTrace}
                  disabled={!traceIdInput.trim()}
                  className="text-sm bg-[#6B7A2A] text-white rounded-md px-3 py-1 hover:bg-[#5a6823] disabled:opacity-40"
                >
                  Go
                </button>
              </div>
              <input
                type="text"
                placeholder="User ID"
                value={userIdFilter}
                onChange={(e) => setUserIdFilter(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && refresh()}
                className="text-sm border border-gray-300 rounded-md px-2 py-1 w-48"
              />
            </div>

            {/* Row 2: Quick time ranges */}
            <div className="flex flex-wrap gap-1 items-center">
              <span className="text-xs text-gray-500 mr-1">Range:</span>
              {QUICK_RANGES.map((r) => (
                <button
                  key={r.minutes}
                  onClick={() => { applyQuickRange(r.minutes); }}
                  className={`text-xs px-2 py-0.5 rounded border transition-colors ${
                    activeQuickRange === r.minutes
                      ? 'bg-[#6B7A2A] text-white border-[#6B7A2A]'
                      : 'border-gray-300 text-gray-600 hover:bg-gray-50'
                  }`}
                >
                  {r.label}
                </button>
              ))}
              <span className="text-xs text-gray-400 mx-1">or</span>
              <input
                type="datetime-local"
                value={startDate}
                onChange={(e) => { setStartDate(e.target.value); setActiveQuickRange(null); }}
                className="text-xs border border-gray-300 rounded px-1.5 py-0.5"
              />
              <span className="text-xs text-gray-400">to</span>
              <input
                type="datetime-local"
                value={endDate}
                onChange={(e) => { setEndDate(e.target.value); setActiveQuickRange(null); }}
                className="text-xs border border-gray-300 rounded px-1.5 py-0.5"
              />
              <button
                onClick={refresh}
                className="text-xs bg-[#6B7A2A] text-white rounded px-2 py-0.5 hover:bg-[#5a6823] ml-1"
              >
                Apply
              </button>
              {(startDate || endDate || userIdFilter) && (
                <button
                  onClick={() => { clearFilters(); setTimeout(refresh, 0); }}
                  className="text-xs text-gray-500 hover:text-gray-700 ml-1"
                >
                  Clear
                </button>
              )}
            </div>
          </div>

          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-medium text-gray-700">
              {traces.length} {traces.length === 1 ? 'trace' : 'traces'}
              {loading && <span className="ml-2 text-gray-400 font-normal">refreshing...</span>}
            </h3>
            <button
              onClick={refresh}
              disabled={loading}
              className="text-sm text-[#6B7A2A] hover:underline disabled:opacity-50"
            >
              Refresh
            </button>
          </div>
          {traces.length === 0 ? (
            <p className="text-gray-400 text-sm">No queries recorded yet.</p>
          ) : (
            <div className="overflow-auto max-h-[60vh]">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-gray-500 border-b">
                    <th className="pb-2 font-medium">Time</th>
                    <th className="pb-2 font-medium">Query</th>
                    <th className="pb-2 font-medium">Tier</th>
                    <th className="pb-2 font-medium">Turns</th>
                    <th className="pb-2 font-medium">Citations</th>
                    <th className="pb-2 font-medium">Cost</th>
                    <th className="pb-2 font-medium"></th>
                  </tr>
                </thead>
                <tbody>
                  {traces.map((t) => (
                    <tr
                      key={t.trace_id}
                      className="border-b border-gray-50 hover:bg-gray-50 cursor-pointer"
                      onClick={() => selectTrace(t.trace_id)}
                    >
                      <td className="py-2 text-xs text-gray-400 whitespace-nowrap">
                        {new Date(t.created_at).toLocaleString(undefined, {
                          month: 'short', day: 'numeric',
                          hour: '2-digit', minute: '2-digit',
                        })}
                      </td>
                      <td className="py-2 max-w-[300px] truncate" title={t.query_preview}>
                        {t.query_preview || '—'}
                      </td>
                      <td className="py-2">
                        <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${TIER_COLORS[t.quality_tier] ?? 'bg-gray-100 text-gray-600'}`}>
                          {t.quality_tier}
                        </span>
                      </td>
                      <td className="py-2">
                        {t.turns_used}
                        {t.forced_synthesis && <span className="ml-1 text-[10px] text-yellow-600">forced</span>}
                      </td>
                      <td className="py-2">
                        {t.chunks_cited}/{t.chunks_retrieved}
                        <span className="ml-1 text-xs text-gray-400">
                          ({(t.citation_rate * 100).toFixed(0)}%)
                        </span>
                      </td>
                      <td className="py-2 text-xs">${t.total_cost_usd.toFixed(3)}</td>
                      <td className="py-2">
                        <span className="text-xs text-[#6B7A2A]">inspect</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {hasMore && (
                <div className="text-center pt-4">
                  <button
                    onClick={loadMore}
                    disabled={loadingMore}
                    className="text-sm text-[#6B7A2A] hover:underline disabled:opacity-50"
                  >
                    {loadingMore ? 'Loading...' : 'Load more'}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {detailLoading && <div className="text-gray-500 text-center">Loading trace...</div>}
    </div>
  )
}


/** Group retrieval events by call_index for per-query_documents display. */
function RetrievalPipelineSection({ events }: { events: RetrievalEvent[] }) {
  // Group events by call_index
  const groups = new Map<number, { query: string; events: RetrievalEvent[] }>()
  for (const ev of events) {
    const idx = ev.call_index ?? 0
    if (!groups.has(idx)) {
      groups.set(idx, { query: ev.tool_query ?? '', events: [] })
    }
    groups.get(idx)!.events.push(ev)
  }
  const sortedGroups = [...groups.entries()].sort((a, b) => a[0] - b[0])

  return (
    <div className="bg-white rounded-lg border border-gray-200 p-5 space-y-4">
      <h3 className="text-sm font-medium text-gray-700">
        Retrieval Pipeline
        <span className="ml-2 text-xs font-normal text-gray-400">
          {events.length} chunks across {sortedGroups.length} query_documents call{sortedGroups.length !== 1 ? 's' : ''}
        </span>
      </h3>

      {sortedGroups.map(([callIndex, group]) => (
        <RetrievalCallGroup key={callIndex} callIndex={callIndex} query={group.query} events={group.events} />
      ))}
    </div>
  )
}

type SortableColumn = 'vector_rank' | 'fts_rank' | 'rrf_rank' | 'rerank_position'

function sortEvents(events: RetrievalEvent[], column: SortableColumn, direction: 'asc' | 'desc'): RetrievalEvent[] {
  return [...events].sort((a, b) => {
    const aVal = a[column]
    const bVal = b[column]
    if (aVal == null && bVal == null) return 0
    if (aVal == null) return 1
    if (bVal == null) return -1
    return direction === 'asc' ? aVal - bVal : bVal - aVal
  })
}

function SortableHeader({ label, column, activeColumn, direction, onSort }: {
  label: string
  column: SortableColumn
  activeColumn: SortableColumn
  direction: 'asc' | 'desc'
  onSort: (col: SortableColumn) => void
}) {
  const active = column === activeColumn
  return (
    <th
      className="pb-2 font-medium cursor-pointer select-none hover:text-gray-800"
      onClick={() => onSort(column)}
    >
      {label}
      {active ? (direction === 'asc' ? ' \u25B2' : ' \u25BC') : ''}
    </th>
  )
}

function ChunkIdCell({ chunkId }: { chunkId: string }) {
  const [detail, setDetail] = useState<{ text: string; section_title: string | null; page_numbers: number[] } | null>(null)
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState(false)

  async function loadDetail() {
    if (detail) { setOpen(!open); return }
    setLoading(true)
    try {
      const { fetchChunkDetail } = await import('@/api/analytics')
      const d = await fetchChunkDetail(chunkId)
      setDetail({ text: d.text, section_title: d.section_title, page_numbers: d.page_numbers })
      setOpen(true)
    } catch {
      setDetail({ text: '(Failed to load chunk)', section_title: null, page_numbers: [] })
      setOpen(true)
    } finally {
      setLoading(false)
    }
  }

  return (
    <td className="py-1.5 max-w-[120px]">
      <button
        onClick={loadDetail}
        className="font-mono text-blue-600 hover:underline text-xs truncate block max-w-[120px]"
        title={chunkId}
      >
        {loading ? '...' : chunkId}
      </button>
      {open && detail && (
        <div className="mt-1 p-2 bg-gray-50 rounded border border-gray-200 text-xs max-w-[400px]">
          {detail.section_title && (
            <div className="text-gray-500 mb-1">{detail.section_title} · p.{detail.page_numbers.join(',')}</div>
          )}
          <div className="text-gray-700 whitespace-pre-wrap max-h-[200px] overflow-y-auto">{detail.text}</div>
        </div>
      )}
    </td>
  )
}

function RetrievalCallGroup({ callIndex, query, events }: { callIndex: number; query: string; events: RetrievalEvent[] }) {
  const [open, setOpen] = useState(false)
  const [sortColumn, setSortColumn] = useState<SortableColumn>('rerank_position')
  const [sortDirection, setSortDirection] = useState<'asc' | 'desc'>('asc')
  const cited = events.filter(e => e.cited_in_answer).length
  const returned = events.filter(e => e.returned_to_agent).length

  const handleSort = (col: SortableColumn) => {
    if (col === sortColumn) {
      setSortDirection(d => d === 'asc' ? 'desc' : 'asc')
    } else {
      setSortColumn(col)
      setSortDirection('asc')
    }
  }

  const sorted = sortEvents(events, sortColumn, sortDirection)

  return (
    <div>
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-2 text-xs text-gray-600 hover:text-gray-800 w-full text-left"
      >
        <svg
          className={`h-3 w-3 shrink-0 transition-transform ${open ? 'rotate-90' : ''}`}
          fill="none" viewBox="0 0 24 24" stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
        </svg>
        <span className="font-medium">Call {callIndex + 1}</span>
        {query && <span className="text-gray-400 truncate max-w-[400px]">"{query}"</span>}
        <span className="ml-auto text-gray-400 shrink-0">
          {events.length} chunks · {returned} returned · {cited} cited
        </span>
      </button>

      {open && (
        <div className="overflow-x-auto mt-2">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-gray-500 border-b">
                <th className="pb-2 font-medium">#</th>
                <th className="pb-2 font-medium">Chunk ID</th>
                <th className="pb-2 font-medium">Document</th>
                <th className="pb-2 font-medium">Source</th>
                <SortableHeader label="Vec Rank" column="vector_rank" activeColumn={sortColumn} direction={sortDirection} onSort={handleSort} />
                <SortableHeader label="FTS Rank" column="fts_rank" activeColumn={sortColumn} direction={sortDirection} onSort={handleSort} />
                <SortableHeader label="RRF Rank" column="rrf_rank" activeColumn={sortColumn} direction={sortDirection} onSort={handleSort} />
                <SortableHeader label="Rerank Pos" column="rerank_position" activeColumn={sortColumn} direction={sortDirection} onSort={handleSort} />
                <th className="pb-2 font-medium">Returned</th>
                <th className="pb-2 font-medium">Cited</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((ev, i) => (
                <tr key={i} className={`border-b border-gray-50 ${ev.cited_in_answer ? 'bg-green-50' : ''}`}>
                  <td className="py-1.5">{ev.global_excerpt_num ?? '-'}</td>
                  <ChunkIdCell chunkId={ev.chunk_id} />
                  <td className="py-1.5 max-w-[200px] truncate">{ev.document_name}</td>
                  <td className="py-1.5">
                    <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                      ev.retrieval_source === 'both' ? 'bg-green-100 text-green-700' :
                      ev.retrieval_source === 'vector' ? 'bg-blue-100 text-blue-700' :
                      'bg-yellow-100 text-yellow-700'
                    }`}>
                      {ev.retrieval_source}
                    </span>
                  </td>
                  <td className="py-1.5">{ev.vector_rank ?? '-'}</td>
                  <td className="py-1.5">{ev.fts_rank ?? '-'}</td>
                  <td className="py-1.5">{ev.rrf_rank}</td>
                  <td className="py-1.5">{ev.rerank_position ?? '-'}</td>
                  <td className="py-1.5">{ev.returned_to_agent ? 'Yes' : 'No'}</td>
                  <td className="py-1.5 font-medium">{ev.cited_in_answer ? 'Yes' : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function CollapsibleText({ label, text }: { label: string; text: string }) {
  const [open, setOpen] = useState(false)
  const truncated = text.length > 120
  const display = open || !truncated ? text : text.slice(0, 120) + '…'
  return (
    <div className="mt-3 text-sm text-gray-600">
      <button
        onClick={() => truncated && setOpen(!open)}
        className={`text-xs font-medium text-gray-400 ${truncated ? 'hover:text-gray-600 cursor-pointer' : 'cursor-default'}`}
      >
        {label}{truncated ? (open ? ' ▾' : ' ▸') : ''}
      </button>
      <p className="mt-0.5 whitespace-pre-wrap">{display}</p>
    </div>
  )
}

function TraceDetailView({ trace }: { trace: TraceDetail }) {
  return (
    <div className="space-y-4">
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <div className="flex items-start justify-between">
          <div>
            <h3 className="text-sm font-medium text-gray-700">Trace: <span className="font-mono text-xs">{trace.trace_id}</span></h3>
            <p className="text-xs text-gray-400 mt-1">
              {new Date(trace.created_at).toLocaleString()} |{' '}
              <span className={`px-1.5 py-0.5 rounded ${TIER_COLORS[trace.quality_tier] ?? ''}`}>
                {trace.quality_tier}
              </span>
              {trace.program && ` | ${trace.program}`}
            </p>
          </div>
          <a
            href={trace.langfuse_url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-sm text-[#6B7A2A] hover:underline"
          >
            Open in Langfuse
          </a>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mt-4">
          <div>
            <span className="text-xs text-gray-500">Turns</span>
            <div className="font-medium">{trace.turns_used} / {trace.max_turns}</div>
          </div>
          <div>
            <span className="text-xs text-gray-500">Cost</span>
            <div className="font-medium">${trace.total_cost_usd.toFixed(4)}</div>
          </div>
          <div>
            <span className="text-xs text-gray-500">Citations</span>
            <div className="font-medium">{trace.chunks_cited} / {trace.chunks_retrieved} ({(trace.citation_rate * 100).toFixed(0)}%)</div>
          </div>
          <div>
            <span className="text-xs text-gray-500">Cache Read</span>
            <div className="font-medium">{trace.cache_read_tokens.toLocaleString()} tokens</div>
          </div>
        </div>

        <div className="flex gap-3 mt-3 text-xs text-gray-500">
          {trace.forced_synthesis && <span className="px-2 py-0.5 bg-yellow-50 text-yellow-700 rounded">Forced synthesis</span>}
          {trace.nudge_injected && <span className="px-2 py-0.5 bg-blue-50 text-blue-700 rounded">Nudge injected</span>}
          {trace.synthesis_condensed && <span className="px-2 py-0.5 bg-purple-50 text-purple-700 rounded">Condensed synthesis</span>}
        </div>

        <CollapsibleText label="Question" text={trace.query_preview} />
        {trace.answer_preview && (
          <CollapsibleText label="Answer" text={trace.answer_preview} />
        )}
      </div>

      {trace.retrieval_events.length > 0 && (
        <RetrievalPipelineSection events={trace.retrieval_events} />
      )}

      {/* Langfuse observation tree */}
      <ObservationTree traceId={trace.trace_id} />
    </div>
  )
}
