import { useEffect, useState } from 'react'
import {
  BarChart, Bar, LineChart, Line, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, PieChart, Pie, Cell, Legend,
} from 'recharts'
import { fetchOverview, fetchCostTrend } from '@/api/analytics'
import type { OverviewData, CostTrendPoint } from '@/api/analytics'
import { StatCard } from '@/components/StatCard'

interface Props {
  days: number
  tier?: string
}

const TIER_COLORS: Record<string, string> = {
  deep: '#7C3AED',
  analytical: '#2563EB',
  focused: '#6B7A2A',
  quick: '#D97706',
}

export function OverviewPage({ days, tier }: Props) {
  const [overview, setOverview] = useState<OverviewData | null>(null)
  const [trend, setTrend] = useState<CostTrendPoint[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    setError(null)
    Promise.all([
      fetchOverview(days, tier),
      fetchCostTrend(days, 'day', tier),
    ])
      .then(([o, t]) => { setOverview(o); setTrend(t) })
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [days, tier])

  if (loading) return <div className="text-gray-500 py-8 text-center">Loading overview...</div>
  if (error) return <div className="text-red-600 py-8 text-center">{error}</div>
  if (!overview) return null

  const tierData = Object.entries(overview.by_tier).map(([key, val]) => ({
    name: key.charAt(0).toUpperCase() + key.slice(1),
    queries: val.query_count,
    cost: Number(val.total_cost.toFixed(2)),
    fill: TIER_COLORS[key] ?? '#9CA3AF',
  }))

  return (
    <div className="space-y-6">
      {/* Stat cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatCard label="Total Queries" value={overview.total_queries} />
        <StatCard
          label="Total Cost"
          value={`$${overview.total_cost.toFixed(2)}`}
          subtitle={`$${overview.avg_cost_per_query.toFixed(3)} avg/query`}
        />
        <StatCard
          label="Avg Citation Rate"
          value={`${(overview.avg_citation_rate * 100).toFixed(1)}%`}
          subtitle={`${overview.avg_chunks_cited.toFixed(1)} of ${overview.avg_chunks_retrieved.toFixed(1)} chunks`}
        />
        <StatCard
          label="Avg Turns"
          value={overview.avg_turns.toFixed(1)}
          subtitle={`${overview.forced_synthesis_count} hit max turns`}
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Cost trend */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Cost Over Time</h3>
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

        {/* Query volume */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Query Volume</h3>
          <ResponsiveContainer width="100%" height={250}>
            <BarChart data={trend}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis
                dataKey="period"
                tickFormatter={(v: string) => new Date(v).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}
                tick={{ fontSize: 12 }}
              />
              <YAxis tick={{ fontSize: 12 }} />
              <Tooltip
                labelFormatter={(v: string) => new Date(v).toLocaleDateString()}
              />
              <Bar dataKey="query_count" fill="#6B7A2A" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>

        {/* Tier breakdown (pie) */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Queries by Tier</h3>
          <ResponsiveContainer width="100%" height={250}>
            <PieChart>
              <Pie data={tierData} dataKey="queries" nameKey="name" cx="50%" cy="50%" outerRadius={80} label>
                {tierData.map((entry, i) => (
                  <Cell key={i} fill={entry.fill} />
                ))}
              </Pie>
              <Tooltip />
              <Legend />
            </PieChart>
          </ResponsiveContainer>
        </div>

        {/* Cost by tier (bar) */}
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Cost by Tier</h3>
          <ResponsiveContainer width="100%" height={250}>
            <BarChart data={tierData} layout="vertical">
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis type="number" tick={{ fontSize: 12 }} tickFormatter={(v: number) => `$${v.toFixed(2)}`} />
              <YAxis type="category" dataKey="name" tick={{ fontSize: 12 }} width={80} />
              <Tooltip formatter={(v: number) => [`$${v.toFixed(2)}`, 'Cost']} />
              <Bar dataKey="cost" radius={[0, 4, 4, 0]}>
                {tierData.map((entry, i) => (
                  <Cell key={i} fill={entry.fill} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>
    </div>
  )
}
