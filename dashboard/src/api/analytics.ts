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
  call_index: number
  tool_query: string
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
  answer_preview: string | null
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
  user_id: string | null
}

export interface TraceFilters {
  tier?: string
  startDate?: string
  endDate?: string
  userId?: string
}

export async function fetchRecentTraces(
  limit = 20, tier?: string, offset = 0, filters?: TraceFilters,
): Promise<RecentTrace[]> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (tier) params.set('tier', tier)
  if (filters?.startDate) params.set('start_date', filters.startDate)
  if (filters?.endDate) params.set('end_date', filters.endDate)
  if (filters?.userId) params.set('user_id', filters.userId)
  const res = await client.get<RecentTrace[]>(`/analytics/traces/recent?${params}`)
  return res.data
}

export async function fetchTraceDetail(traceId: string): Promise<TraceDetail> {
  const res = await client.get<TraceDetail>(`/analytics/trace/${traceId}`)
  return res.data
}

// ── Langfuse observation tree ────────────────────────────────────────────────

export interface ObservationUsage {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  input_cost: number
  output_cost: number
  total_cost: number
}

export interface ObservationNode {
  id: string
  parent_id: string | null
  type: 'SPAN' | 'GENERATION' | 'EVENT'
  name: string
  start_time: string | null
  end_time: string | null
  duration_ms: number | null
  model: string | null
  level: string
  status_message: string | null
  metadata: Record<string, unknown>
  input_preview: string | null
  output_preview: string | null
  has_full_input: boolean
  has_full_output: boolean
  usage: ObservationUsage | null
  children: ObservationNode[]
}

export interface TraceObservations {
  observations: ObservationNode[]
  langfuse_disabled?: boolean
  error?: string
}

export interface ObservationDetail {
  id: string
  input: unknown
  output: unknown
}

export async function fetchTraceObservations(traceId: string): Promise<TraceObservations> {
  const res = await client.get<TraceObservations>(`/analytics/trace/${traceId}/observations`)
  return res.data
}

export async function fetchObservationDetail(observationId: string): Promise<ObservationDetail> {
  const res = await client.get<ObservationDetail>(`/analytics/observation/${observationId}`)
  return res.data
}

// ── Ingestion analytics ──────────────────────────────────────────────────────

export interface IngestionOverviewData {
  total_documents: number
  total_cost: number
  avg_cost_per_document: number
  avg_cost_per_page: number
  total_pages: number
  total_chunks: number
  avg_duration_ms: number
  // Per-stage costs
  toc_cost: number
  abbreviation_cost: number
  figure_cost: number
  table_cost: number
  entity_cost: number
  summary_cost: number
  excel_layout_cost: number
  // Per-stage call counts
  toc_calls: number
  abbreviation_calls: number
  figure_calls: number
  table_calls: number
  entity_calls: number
  summary_calls: number
  excel_calls: number
  // File type breakdown
  pdf_count: number
  excel_count: number
}

export interface IngestionCostTrendPoint {
  period: string
  document_count: number
  total_cost: number
  avg_cost: number
}

export interface RecentIngestionTrace {
  trace_id: string
  created_at: string
  document_id: string
  filename: string
  file_type: string
  page_count: number | null
  chunk_count: number | null
  total_cost_usd: number
  total_duration_ms: number | null
  entity_extraction_enabled: boolean
  status: string
  figure_extraction_cost: number
  table_extraction_cost: number
  entity_extraction_cost: number
  toc_extraction_cost: number
  abbreviation_extraction_cost: number
  summary_generation_cost: number
  excel_layout_cost: number
  langfuse_url: string
}

export async function fetchIngestionOverview(days = 7): Promise<IngestionOverviewData> {
  const params = new URLSearchParams({ days: String(days) })
  const res = await client.get<IngestionOverviewData>(`/analytics/ingestion/overview?${params}`)
  return res.data
}

export async function fetchIngestionCostTrend(days = 30, granularity = 'day'): Promise<IngestionCostTrendPoint[]> {
  const params = new URLSearchParams({ days: String(days), granularity })
  const res = await client.get<IngestionCostTrendPoint[]>(`/analytics/ingestion/cost-trend?${params}`)
  return res.data
}

export async function fetchRecentIngestionTraces(limit = 20): Promise<RecentIngestionTrace[]> {
  const params = new URLSearchParams({ limit: String(limit) })
  const res = await client.get<RecentIngestionTrace[]>(`/analytics/ingestion/traces/recent?${params}`)
  return res.data
}

// ── Chunk detail ─────────────────────────────────────────────────────────────

export interface ChunkDetail {
  chunk_id: string
  document_id: string
  document_name: string
  text: string
  page_numbers: number[]
  doc_page_numbers: string[] | null
  section_title: string | null
  chunk_type: string | null
  token_count: number
}

export async function fetchChunkDetail(chunkId: string): Promise<ChunkDetail> {
  const res = await client.get<ChunkDetail>(`/analytics/chunk/${chunkId}`)
  return res.data
}
