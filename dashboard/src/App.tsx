import { useState } from 'react'
import { useAuth } from '@/hooks/useAuth'
import { OverviewPage } from '@/pages/OverviewPage'
import { RetrievalPage } from '@/pages/RetrievalPage'
import { TracesPage } from '@/pages/TracesPage'
import { CachePage } from '@/pages/CachePage'
import { IngestionPage } from '@/pages/IngestionPage'

type Tab = 'overview' | 'retrieval' | 'cache' | 'traces' | 'ingestion'

const TABS: { id: Tab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'retrieval', label: 'Retrieval' },
  { id: 'cache', label: 'Cache' },
  { id: 'traces', label: 'Query Inspector' },
  { id: 'ingestion', label: 'Ingestion' },
]

export default function App() {
  const { isLoading, user } = useAuth()
  const [activeTab, setActiveTab] = useState<Tab>('overview')
  const [days, setDays] = useState(7)
  const [tier, setTier] = useState<string>('')

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-screen bg-gray-50">
        <div className="text-gray-500 text-lg">Loading dashboard...</div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-gray-50 font-[Inter]">
      {/* Header */}
      <header className="bg-white border-b border-gray-200 px-6 py-4">
        <div className="max-w-7xl mx-auto flex items-center justify-between">
          <div>
            <h1 className="text-xl font-semibold text-gray-900">Analytics Dashboard</h1>
            <p className="text-sm text-gray-500">SIP Document Analyzer</p>
          </div>
          <div className="flex items-center gap-4">
            {/* Filters */}
            {activeTab !== 'traces' && (
              <select
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
                className="text-sm border border-gray-300 rounded-md px-3 py-1.5 bg-white"
              >
                <option value={1}>Last 24h</option>
                <option value={7}>Last 7 days</option>
                <option value={14}>Last 14 days</option>
                <option value={30}>Last 30 days</option>
                <option value={90}>Last 90 days</option>
              </select>
            )}
            {activeTab !== 'ingestion' && activeTab !== 'traces' && (
              <select
                value={tier}
                onChange={(e) => setTier(e.target.value)}
                className="text-sm border border-gray-300 rounded-md px-3 py-1.5 bg-white"
              >
                <option value="">All tiers</option>
                <option value="deep">Deep</option>
                <option value="analytical">Analytical</option>
                <option value="focused">Focused</option>
                <option value="quick">Quick</option>
              </select>
            )}
            <span className="text-sm text-gray-400">{user?.email}</span>
          </div>
        </div>
      </header>

      {/* Tab bar */}
      <nav className="bg-white border-b border-gray-200">
        <div className="max-w-7xl mx-auto px-6">
          <div className="flex gap-6">
            {TABS.map((tab) => (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                className={`py-3 text-sm font-medium border-b-2 transition-colors ${
                  activeTab === tab.id
                    ? 'border-[#6B7A2A] text-[#6B7A2A]'
                    : 'border-transparent text-gray-500 hover:text-gray-700'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>
      </nav>

      {/* Content */}
      <main className="max-w-7xl mx-auto px-6 py-6">
        {activeTab === 'overview' && <OverviewPage days={days} tier={tier || undefined} />}
        {activeTab === 'retrieval' && <RetrievalPage days={days} tier={tier || undefined} />}
        {activeTab === 'cache' && <CachePage days={days} tier={tier || undefined} />}
        {activeTab === 'traces' && <TracesPage days={days} tier={tier || undefined} />}
        {activeTab === 'ingestion' && <IngestionPage days={days} />}
      </main>
    </div>
  )
}
