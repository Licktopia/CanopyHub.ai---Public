import { useEffect, useState } from 'react'
import {
  PieChart, Pie, Cell, Tooltip, ResponsiveContainer, Legend,
} from 'recharts'
import { fetchCache } from '@/api/analytics'
import type { CacheData } from '@/api/analytics'
import { StatCard } from '@/components/StatCard'

interface Props {
  days: number
  tier?: string
}

export function CachePage({ days, tier }: Props) {
  const [data, setData] = useState<CacheData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setLoading(true)
    setError(null)
    fetchCache(days, tier)
      .then(setData)
      .catch((e) => setError(e.message ?? 'Failed to load'))
      .finally(() => setLoading(false))
  }, [days, tier])

  if (loading) return <div className="text-gray-500 py-8 text-center">Loading cache analytics...</div>
  if (error) return <div className="text-red-600 py-8 text-center">{error}</div>
  if (!data) return null

  const tokenBreakdown = [
    { name: 'Cache Read (0.1x cost)', value: data.total_cache_read, fill: '#6B7A2A' },
    { name: 'Cache Write (1.25-2x cost)', value: data.total_cache_write, fill: '#D97706' },
    { name: 'Uncached', value: Math.max(0, data.total_prompt_tokens - data.total_cache_read - data.total_cache_write), fill: '#9CA3AF' },
  ].filter(d => d.value > 0)

  const fmt = (n: number) => n >= 1_000_000
    ? `${(n / 1_000_000).toFixed(1)}M`
    : n >= 1_000
    ? `${(n / 1_000).toFixed(0)}K`
    : String(n)

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatCard
          label="Cache Hit Rate"
          value={`${(data.cache_hit_rate * 100).toFixed(1)}%`}
          subtitle={`${fmt(data.total_cache_read)} of ${fmt(data.total_prompt_tokens)} tokens`}
        />
        <StatCard
          label="Estimated Savings"
          value={`$${data.estimated_savings_usd.toFixed(2)}`}
          subtitle="vs. uncached pricing"
        />
        <StatCard label="Cache Reads" value={fmt(data.total_cache_read)} />
        <StatCard label="Cache Writes" value={fmt(data.total_cache_write)} />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">Token Distribution</h3>
          <ResponsiveContainer width="100%" height={300}>
            <PieChart>
              <Pie data={tokenBreakdown} dataKey="value" nameKey="name" cx="50%" cy="50%" outerRadius={100} label={({ name, percent }) => `${name}: ${(percent * 100).toFixed(0)}%`}>
                {tokenBreakdown.map((entry, i) => (
                  <Cell key={i} fill={entry.fill} />
                ))}
              </Pie>
              <Tooltip formatter={(v: number) => [fmt(v), 'Tokens']} />
              <Legend />
            </PieChart>
          </ResponsiveContainer>
        </div>

        <div className="bg-white rounded-lg border border-gray-200 p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-4">How Cache Savings Work</h3>
          <div className="text-sm text-gray-600 space-y-3">
            <p>
              Anthropic charges different rates depending on cache state:
            </p>
            <ul className="list-disc pl-5 space-y-1">
              <li><strong>Cache read</strong>: 0.1x base price (90% savings)</li>
              <li><strong>Cache write (5m TTL)</strong>: 1.25x base price (tool results)</li>
              <li><strong>Cache write (1h TTL)</strong>: 2x base price (system prompt)</li>
              <li><strong>Uncached</strong>: 1x base price</li>
            </ul>
            <p>
              The system prompt is cached for 1 hour (shared across queries).
              Tool results are cached for 5 minutes (shared within an agent run).
              A high cache read % means your queries are benefiting from prompt reuse.
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}
