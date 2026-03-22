import { useEffect, useState } from 'react'
import { fetchCostTrend, fetchTraceDetail } from '@/api/analytics'
import type { CostTrendPoint, TraceDetail, RetrievalEvent } from '@/api/analytics'

interface Props {
  days: number
  tier?: string
}

export function TracesPage({ days, tier }: Props) {
  const [traces, setTraces] = useState<CostTrendPoint[]>([])
  const [selectedTrace, setSelectedTrace] = useState<TraceDetail | null>(null)
  const [traceId, setTraceId] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Load recent activity summary
  useEffect(() => {
    fetchCostTrend(days, 'day', tier)
      .then(setTraces)
      .catch(() => {})
  }, [days, tier])

  async function loadTrace() {
    if (!traceId.trim()) return
    setLoading(true)
    setError(null)
    try {
      const detail = await fetchTraceDetail(traceId.trim())
      setSelectedTrace(detail)
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Trace not found'
      setError(msg)
      setSelectedTrace(null)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-6">
      {/* Search bar */}
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <h3 className="text-sm font-medium text-gray-700 mb-3">Query Inspector</h3>
        <div className="flex gap-3">
          <input
            type="text"
            value={traceId}
            onChange={(e) => setTraceId(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && loadTrace()}
            placeholder="Paste a trace_id from the usage event..."
            className="flex-1 text-sm border border-gray-300 rounded-md px-3 py-2"
          />
          <button
            onClick={loadTrace}
            disabled={loading}
            className="px-4 py-2 text-sm font-medium text-white bg-[#6B7A2A] rounded-md hover:bg-[#5a6823] disabled:opacity-50"
          >
            {loading ? 'Loading...' : 'Inspect'}
          </button>
        </div>
        {error && <p className="text-red-600 text-sm mt-2">{error}</p>}
        <p className="text-xs text-gray-400 mt-2">
          The trace_id is included in the SSE usage event at the end of every agent query.
          Copy it from the browser dev tools (Network tab, SSE events) or from the query response.
        </p>
      </div>

      {/* Trace detail */}
      {selectedTrace && <TraceDetailView trace={selectedTrace} />}

      {/* Recent activity summary */}
      {!selectedTrace && traces.length > 0 && (
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-3">Recent Activity</h3>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-gray-500 border-b">
                  <th className="pb-2 font-medium">Date</th>
                  <th className="pb-2 font-medium">Queries</th>
                  <th className="pb-2 font-medium">Total Cost</th>
                  <th className="pb-2 font-medium">Avg Cost</th>
                </tr>
              </thead>
              <tbody>
                {traces.map((t, i) => (
                  <tr key={i} className="border-b border-gray-50">
                    <td className="py-2">{new Date(t.period).toLocaleDateString()}</td>
                    <td className="py-2">{t.query_count}</td>
                    <td className="py-2">${t.total_cost.toFixed(3)}</td>
                    <td className="py-2">${t.avg_cost.toFixed(4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}


function TraceDetailView({ trace }: { trace: TraceDetail }) {
  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <div className="flex items-start justify-between">
          <div>
            <h3 className="text-sm font-medium text-gray-700">Trace: {trace.trace_id}</h3>
            <p className="text-xs text-gray-400 mt-1">
              {new Date(trace.created_at).toLocaleString()} | {trace.quality_tier} tier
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

        <div className="mt-3 text-sm text-gray-600">
          <span className="text-xs text-gray-400">Query: </span>
          {trace.query_preview}
        </div>
      </div>

      {/* Retrieval events */}
      {trace.retrieval_events.length > 0 && (
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-3">
            Retrieval Pipeline ({trace.retrieval_events.length} chunks)
          </h3>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left text-gray-500 border-b">
                  <th className="pb-2 font-medium">#</th>
                  <th className="pb-2 font-medium">Document</th>
                  <th className="pb-2 font-medium">Source</th>
                  <th className="pb-2 font-medium">Vec Rank</th>
                  <th className="pb-2 font-medium">FTS Rank</th>
                  <th className="pb-2 font-medium">RRF Rank</th>
                  <th className="pb-2 font-medium">Rerank Pos</th>
                  <th className="pb-2 font-medium">Returned</th>
                  <th className="pb-2 font-medium">Cited</th>
                </tr>
              </thead>
              <tbody>
                {trace.retrieval_events.map((ev: RetrievalEvent, i: number) => (
                  <tr key={i} className={`border-b border-gray-50 ${ev.cited_in_answer ? 'bg-green-50' : ''}`}>
                    <td className="py-1.5">{ev.global_excerpt_num ?? '-'}</td>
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
        </div>
      )}
    </div>
  )
}
