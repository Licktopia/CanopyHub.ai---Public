import { useEffect, useState } from 'react'
import {
  BarChart, Bar, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, Cell, Legend,
} from 'recharts'
import { fetchRetrieval } from '@/api/analytics'
import type { RetrievalData } from '@/api/analytics'
import { StatCard } from '@/components/StatCard'

interface Props {
  days: number
  tier?: string
}

export function RetrievalPage({ days, tier }: Props) {
  const [data, setData] = useState<RetrievalData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    setError(null)
    fetchRetrieval(days, tier)
      .then(setData)
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [days, tier])

  if (loading) return <div className="text-gray-500 py-8 text-center">Loading retrieval analytics...</div>
  if (error) return <div className="text-red-600 py-8 text-center">{error}</div>
  if (!data) return null

  const sourceBreakdown = [
    { name: 'Vector Only', retrieved: data.vector_only ?? 0, cited: data.cited_vector ?? 0, fill: '#2563EB' },
    { name: 'FTS Only', retrieved: data.fts_only ?? 0, cited: data.cited_fts ?? 0, fill: '#D97706' },
    { name: 'Both', retrieved: data.both_sources ?? 0, cited: data.cited_both ?? 0, fill: '#6B7A2A' },
  ]

  const rerankerComparison = [
    { name: 'Cited', position: data.avg_rerank_cited ?? 0, fill: '#6B7A2A' },
    { name: 'Not Cited', position: data.avg_rerank_uncited ?? 0, fill: '#9CA3AF' },
  ]

  return (
    <div className="space-y-6">
      {/* Stat cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatCard
          label="Citation Rate"
          value={`${(data.citation_rate * 100).toFixed(1)}%`}
          subtitle={`${data.total_cited ?? 0} of ${data.total_chunks ?? 0} chunks cited`}
        />
        <StatCard
          label="Avg Reranker Pos (Cited)"
          value={data.avg_rerank_cited?.toFixed(1) ?? 'N/A'}
          subtitle="Lower is better"
        />
        <StatCard
          label="Avg Reranker Pos (Uncited)"
          value={data.avg_rerank_uncited?.toFixed(1) ?? 'N/A'}
          subtitle="Gap shows reranker effectiveness"
        />
        <StatCard
          label="Avg Vector Rank (Cited)"
          value={data.avg_vector_rank_cited?.toFixed(1) ?? 'N/A'}
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Source breakdown */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Retrieved vs. Cited by Source</h3>
          <ResponsiveContainer width="100%" height={280}>
            <BarChart data={sourceBreakdown}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis dataKey="name" tick={{ fontSize: 12 }} />
              <YAxis tick={{ fontSize: 12 }} />
              <Tooltip />
              <Legend />
              <Bar dataKey="retrieved" name="Retrieved" fill="#CBD5E1" radius={[4, 4, 0, 0]} />
              <Bar dataKey="cited" name="Cited" radius={[4, 4, 0, 0]}>
                {sourceBreakdown.map((entry, i) => (
                  <Cell key={i} fill={entry.fill} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>

        {/* Reranker effectiveness */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Avg Reranker Position: Cited vs. Uncited</h3>
          <ResponsiveContainer width="100%" height={280}>
            <BarChart data={rerankerComparison}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis dataKey="name" tick={{ fontSize: 12 }} />
              <YAxis tick={{ fontSize: 12 }} label={{ value: 'Avg Position', angle: -90, position: 'insideLeft', style: { fontSize: 12 } }} />
              <Tooltip />
              <Bar dataKey="position" name="Avg Position" radius={[4, 4, 0, 0]}>
                {rerankerComparison.map((entry, i) => (
                  <Cell key={i} fill={entry.fill} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
          <p className="text-xs text-gray-400 mt-2">
            A large gap between cited and uncited positions means the reranker is effectively
            promoting relevant chunks. A small gap suggests tuning opportunities.
          </p>
        </div>
      </div>
    </div>
  )
}
