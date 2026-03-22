import { useEffect, useState } from 'react'
import {
  BarChart, Bar, LineChart, Line, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, PieChart, Pie, Cell, Legend,
} from 'recharts'
import {
  fetchIngestionOverview, fetchIngestionCostTrend, fetchRecentIngestionTraces,
} from '@/api/analytics'
import type { IngestionOverviewData, IngestionCostTrendPoint, RecentIngestionTrace } from '@/api/analytics'
import { StatCard } from '@/components/StatCard'

interface Props {
  days: number
}

const STAGE_COLORS: Record<string, string> = {
  Entity: '#7C3AED',
  Figure: '#2563EB',
  Table: '#0891B2',
  TOC: '#6B7A2A',
  Abbreviation: '#D97706',
  Summary: '#DC2626',
  'Excel Layout': '#9333EA',
}

export function IngestionPage({ days }: Props) {
  const [overview, setOverview] = useState<IngestionOverviewData | null>(null)
  const [trend, setTrend] = useState<IngestionCostTrendPoint[]>([])
  const [traces, setTraces] = useState<RecentIngestionTrace[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    setError(null)
    Promise.all([
      fetchIngestionOverview(days),
      fetchIngestionCostTrend(days, 'day'),
      fetchRecentIngestionTraces(20),
    ])
      .then(([o, t, r]) => { setOverview(o); setTrend(t); setTraces(r) })
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [days])

  if (loading) return <div className="text-gray-500 py-8 text-center">Loading ingestion analytics...</div>
  if (error) return <div className="text-red-600 py-8 text-center">{error}</div>
  if (!overview) return null

  const stageCostData = [
    { name: 'Entity', cost: Number(overview.entity_cost), calls: overview.entity_calls },
    { name: 'Figure', cost: Number(overview.figure_cost), calls: overview.figure_calls },
    { name: 'Table', cost: Number(overview.table_cost), calls: overview.table_calls },
    { name: 'TOC', cost: Number(overview.toc_cost), calls: overview.toc_calls },
    { name: 'Abbreviation', cost: Number(overview.abbreviation_cost), calls: overview.abbreviation_calls },
    { name: 'Summary', cost: Number(overview.summary_cost), calls: overview.summary_calls },
    { name: 'Excel Layout', cost: Number(overview.excel_layout_cost), calls: overview.excel_calls },
  ].filter(d => d.cost > 0 || d.calls > 0)

  const fileTypeData = [
    { name: 'PDF', value: overview.pdf_count, fill: '#2563EB' },
    { name: 'Excel', value: overview.excel_count, fill: '#6B7A2A' },
  ].filter(d => d.value > 0)

  const avgDurationSec = overview.avg_duration_ms > 0
    ? (overview.avg_duration_ms / 1000).toFixed(1) + 's'
    : 'N/A'

  return (
    <div className="space-y-6">
      {/* Stat cards */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
        <StatCard label="Documents" value={overview.total_documents} />
        <StatCard
          label="Total Cost"
          value={`$${Number(overview.total_cost).toFixed(2)}`}
          subtitle={`$${Number(overview.avg_cost_per_document).toFixed(3)} avg/doc`}
        />
        <StatCard
          label="Cost / Page"
          value={`$${Number(overview.avg_cost_per_page).toFixed(4)}`}
          subtitle={`${overview.total_pages.toLocaleString()} pages total`}
        />
        <StatCard
          label="Chunks"
          value={overview.total_chunks.toLocaleString()}
        />
        <StatCard
          label="Avg Duration"
          value={avgDurationSec}
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Cost by pipeline stage */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Cost by Pipeline Stage</h3>
          <ResponsiveContainer width="100%" height={250}>
            <BarChart data={stageCostData} layout="vertical">
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis type="number" tick={{ fontSize: 12 }} tickFormatter={(v: number) => `$${v.toFixed(2)}`} />
              <YAxis type="category" dataKey="name" tick={{ fontSize: 12 }} width={90} />
              <Tooltip
                formatter={(v: number, _name: string, props: { payload?: { calls: number } }) => [
                  `$${v.toFixed(4)} (${props.payload?.calls ?? 0} calls)`, 'Cost',
                ]}
              />
              <Bar dataKey="cost" radius={[0, 4, 4, 0]}>
                {stageCostData.map((entry, i) => (
                  <Cell key={i} fill={STAGE_COLORS[entry.name] ?? '#9CA3AF'} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>

        {/* Cost trend */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Ingestion Cost Over Time</h3>
          <ResponsiveContainer width="100%" height={250}>
            <LineChart data={trend}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis
                dataKey="period"
                tickFormatter={(v: string) => new Date(v).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}
                tick={{ fontSize: 12 }}
              />
              <YAxis tick={{ fontSize: 12 }} tickFormatter={(v: number) => `$${v.toFixed(2)}`} />
              <Tooltip
                formatter={(v: number) => [`$${v.toFixed(3)}`, 'Cost']}
                labelFormatter={(v: string) => new Date(v).toLocaleDateString()}
              />
              <Line type="monotone" dataKey="total_cost" stroke="#6B7A2A" strokeWidth={2} dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>

        {/* File type breakdown */}
        {fileTypeData.length > 0 && (
          <div className="bg-white rounded-lg border border-gray-200 p-5">
            <h3 className="text-sm font-medium text-gray-700 mb-4">Documents by File Type</h3>
            <ResponsiveContainer width="100%" height={250}>
              <PieChart>
                <Pie data={fileTypeData} dataKey="value" nameKey="name" cx="50%" cy="50%" outerRadius={80} label>
                  {fileTypeData.map((entry, i) => (
                    <Cell key={i} fill={entry.fill} />
                  ))}
                </Pie>
                <Tooltip />
                <Legend />
              </PieChart>
            </ResponsiveContainer>
          </div>
        )}

        {/* Document volume */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Document Volume</h3>
          <ResponsiveContainer width="100%" height={250}>
            <BarChart data={trend}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis
                dataKey="period"
                tickFormatter={(v: string) => new Date(v).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}
                tick={{ fontSize: 12 }}
              />
              <YAxis tick={{ fontSize: 12 }} />
              <Tooltip labelFormatter={(v: string) => new Date(v).toLocaleDateString()} />
              <Bar dataKey="document_count" fill="#6B7A2A" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Recent ingestion traces table */}
      <div className="bg-white rounded-lg border border-gray-200 p-5">
        <h3 className="text-sm font-medium text-gray-700 mb-4">Recent Ingestions</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-gray-500 border-b border-gray-100">
                <th className="pb-2 pr-4">Filename</th>
                <th className="pb-2 pr-4">Type</th>
                <th className="pb-2 pr-4 text-right">Pages</th>
                <th className="pb-2 pr-4 text-right">Chunks</th>
                <th className="pb-2 pr-4 text-right">Cost</th>
                <th className="pb-2 pr-4 text-right">Duration</th>
                <th className="pb-2 pr-4">Status</th>
                <th className="pb-2 pr-4">Date</th>
                <th className="pb-2">Trace</th>
              </tr>
            </thead>
            <tbody>
              {traces.map((t) => (
                <tr key={t.trace_id} className="border-b border-gray-50 hover:bg-gray-50">
                  <td className="py-2 pr-4 font-medium text-gray-900 max-w-[200px] truncate" title={t.filename}>
                    {t.filename}
                  </td>
                  <td className="py-2 pr-4">
                    <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${
                      t.file_type === 'pdf' ? 'bg-blue-50 text-blue-700' : 'bg-green-50 text-green-700'
                    }`}>
                      {t.file_type.toUpperCase()}
                    </span>
                  </td>
                  <td className="py-2 pr-4 text-right text-gray-600">{t.page_count ?? '—'}</td>
                  <td className="py-2 pr-4 text-right text-gray-600">{t.chunk_count ?? '—'}</td>
                  <td className="py-2 pr-4 text-right font-mono text-gray-900">
                    ${Number(t.total_cost_usd).toFixed(3)}
                  </td>
                  <td className="py-2 pr-4 text-right text-gray-600">
                    {t.total_duration_ms ? `${(t.total_duration_ms / 1000).toFixed(1)}s` : '—'}
                  </td>
                  <td className="py-2 pr-4">
                    <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${
                      t.status === 'completed' ? 'bg-green-50 text-green-700' : 'bg-red-50 text-red-700'
                    }`}>
                      {t.status}
                    </span>
                  </td>
                  <td className="py-2 pr-4 text-gray-500 text-xs">
                    {new Date(t.created_at).toLocaleDateString()}
                  </td>
                  <td className="py-2">
                    <a
                      href={t.langfuse_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-xs text-blue-600 hover:underline"
                    >
                      View
                    </a>
                  </td>
                </tr>
              ))}
              {traces.length === 0 && (
                <tr>
                  <td colSpan={9} className="py-8 text-center text-gray-400">
                    No ingestion traces found for the selected time range.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
