import client from './client'

export interface OverviewData {
  total_queries: number
  total_cost: number
  avg_cost_per_query: number
  avg_turns: number
  avg_citation_rate: number
  forced_synthesis_count: number
  avg_chunks_retrieved: number
  avg_chunks_cited: number
  by_tier: Record<string, TierBreakdown>
}

export interface TierBreakdown {
  quality_tier: string
  query_count: number
  total_cost: number
  avg_cost: number
  avg_turns: number
  avg_citation_rate: number
}

export interface RetrievalData {
  total_chunks: number
  total_cited: number
  citation_rate: number
  vector_only: number
  fts_only: number
  both_sources: number
  cited_vector: number
  cited_fts: number
  cited_both: number
  avg_rerank_cited: number | null
  avg_rerank_uncited: number | null
  avg_vector_rank_cited: number | null
  avg_fts_rank_cited: number | null
}

export interface CostTrendPoint {
  period: string
  query_count: number
  total_cost: number
  avg_cost: number
}

export interface CacheData {
  total_prompt_tokens: number
  total_cache_read: number
  total_cache_write: number
  total_cost: number
  cache_hit_rate: number
  estimated_savings_usd: number
}

export interface RetrievalEvent {
  chunk_id: string
  document_name: string
  retrieval_source: string
  vector_rank: number | null
  fts_rank: number | null
  rrf_rank: number
  rrf_score: number
  rerank_position: number | null
  rerank_score: number | null
  returned_to_agent: boolean
  cited_in_answer: boolean
  global_excerpt_num: number | null
}

export interface TraceDetail {
  trace_id: string
  created_at: string
  quality_tier: string
  program: string | null
  environment: string
  user_id: string | null
  bundle_id: string | null
  document_id: string | null
  query_preview: string
  turns_used: number
  max_turns: number
  forced_synthesis: boolean
  nudge_injected: boolean
  total_cost_usd: number
  prompt_tokens: number
  completion_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  chunks_retrieved: number
  chunks_cited: number
  citation_rate: number
  synthesis_model: string | null
  synthesis_condensed: boolean
  answer_length: number
  retrieval_events: RetrievalEvent[]
  langfuse_url: string
}

export async function fetchOverview(days = 7, tier?: string): Promise<OverviewData> {
  const params = new URLSearchParams({ days: String(days) })
  if (tier) params.set('tier', tier)
  const res = await client.get<OverviewData>(`/analytics/overview?${params}`)
  return res.data
}

export async function fetchRetrieval(days = 7, tier?: string): Promise<RetrievalData> {
  const params = new URLSearchParams({ days: String(days) })
  if (tier) params.set('tier', tier)
  const res = await client.get<RetrievalData>(`/analytics/retrieval?${params}`)
  return res.data
}

export async function fetchCostTrend(days = 30, granularity = 'day', tier?: string): Promise<CostTrendPoint[]> {
  const params = new URLSearchParams({ days: String(days), granularity })
  if (tier) params.set('tier', tier)
  const res = await client.get<CostTrendPoint[]>(`/analytics/cost-trend?${params}`)
  return res.data
}

export async function fetchCache(days = 7, tier?: string): Promise<CacheData> {
  const params = new URLSearchParams({ days: String(days) })
  if (tier) params.set('tier', tier)
  const res = await client.get<CacheData>(`/analytics/cache?${params}`)
  return res.data
}

export interface RecentTrace {
  trace_id: string
  created_at: string
  quality_tier: string
  query_preview: string
  turns_used: number
  total_cost_usd: number
  chunks_retrieved: number
  chunks_cited: number
  citation_rate: number
  forced_synthesis: boolean
}

export async function fetchRecentTraces(limit = 20, tier?: string): Promise<RecentTrace[]> {
  const params = new URLSearchParams({ limit: String(limit) })
  if (tier) params.set('tier', tier)
  const res = await client.get<RecentTrace[]>(`/analytics/traces/recent?${params}`)
  return res.data
}

export async function fetchTraceDetail(traceId: string): Promise<TraceDetail> {
  const res = await client.get<TraceDetail>(`/analytics/trace/${traceId}`)
  return res.data
}
