import { useEffect, useState } from 'react'
import { fetchRecentTraces, fetchTraceDetail } from '@/api/analytics'
import type { RecentTrace, TraceDetail, RetrievalEvent } from '@/api/analytics'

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

export function TracesPage({ days: _days, tier }: Props) {
  const [traces, setTraces] = useState<RecentTrace[]>([])
  const [selectedTrace, setSelectedTrace] = useState<TraceDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    fetchRecentTraces(50, tier)
      .then(setTraces)
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [tier])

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

  if (loading) return <div className="text-gray-500 py-8 text-center">Loading recent queries...</div>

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
          <h3 className="text-sm font-medium text-gray-700 mb-3">
            Recent Queries ({traces.length})
          </h3>
          {traces.length === 0 ? (
            <p className="text-gray-400 text-sm">No queries recorded yet.</p>
          ) : (
            <div className="overflow-x-auto">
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
            </div>
          )}
        </div>
      )}

      {detailLoading && <div className="text-gray-500 text-center">Loading trace...</div>}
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

        <div className="mt-3 text-sm text-gray-600">
          <span className="text-xs text-gray-400">Query: </span>
          {trace.query_preview}
        </div>
      </div>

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
