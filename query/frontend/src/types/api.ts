/**
 * TypeScript interfaces mirroring the backend Pydantic schemas (app/models/schemas.py).
 * Keep in sync with the backend when schemas change.
 */

// ── Enums ────────────────────────────────────────────────────────────────────

/** Regulatory program a bundle is associated with. */
export type ProgramType = 'regional_haze' | 'naaqs'

export const PROGRAM_LABELS: Record<ProgramType, string> = {
  regional_haze: 'Regional Haze',
  naaqs: 'NAAQS',
}

export type ChunkType = 'text' | 'table' | 'table_description' | 'figure_description'

/** Document type for Bluebook legal citation formatting. */
export type CitationType = 'federal_register' | 'cfr' | 'state_sip' | 'report' | 'unknown'

// ── Citation Models ─────────────────────────────────────────────────────────

export interface FederalRegisterCitation {
  volume: number
  start_page: number
  end_page: number | null
  date: string  // ISO date
  title: string
  fr_page_offset: number | null
}

export interface CFRCitation {
  title_number: number
  part: string
  section: string | null
  year: number
}

export interface StateSIPCitation {
  state: string
  agency: string
  title: string
  date: string  // ISO date
  fr_approval_cite: string | null
}

export interface ReportCitation {
  author: string
  title: string
  date: string  // ISO date
  url: string | null
}

export interface CitationMetadata {
  citation_type: CitationType
  federal_register: FederalRegisterCitation | null
  cfr: CFRCitation | null
  state_sip: StateSIPCitation | null
  report: ReportCitation | null
  verified: boolean
  page_offset: number | null
}

/** User-selected quality/cost tier for agent queries. */
export type QualityTier = 'deep' | 'analytical' | 'focused' | 'quick'

/** Structural position of a document within a bundle. */
export type BundleRole = 'master' | 'appendix' | 'supporting'

// ── Bundle Records ────────────────────────────────────────────────────────────

/** One document's membership entry within a bundle. */
export interface BundleDocumentEntry {
  document_id: string
  filename: string
  bundle_role: BundleRole
  /** Free-text label e.g. "Appendix A — Emissions Inventory", "EPA Proposal" */
  role: string | null
  /** Longer description for supporting documents — injected into system prompt. */
  description: string | null
}

/** A named group of related documents that form one logical filing. */
export interface BundleRecord {
  bundle_id: string
  title: string
  created_at: string  // ISO-8601
  /** document_id of the master document, or null if none designated. */
  master_document_id: string | null
  documents: BundleDocumentEntry[]
  program: ProgramType
  /** Monotonically increasing version number within this logical filing. */
  version: number
  /** ISO-8601 UTC. Set when this bundle has been replaced by a newer version. null = active. */
  superseded_at: string | null
  /** bundle_id of the successor bundle. null if not superseded or successor deleted. */
  superseded_by: string | null
}

export interface CreateBundleRequest {
  title: string
  program: ProgramType
}

export interface AssignDocumentRequest {
  bundle_id: string
  bundle_role: BundleRole
  role?: string | null
  description?: string | null
}

// ── Document Records ─────────────────────────────────────────────────────────

export interface DocumentSection {
  section_title: string
  start_page: number
  end_page: number
  start_doc_page: string | null
  end_doc_page: string | null
  /** Hierarchy depth: 1 = top-level, 2 = subsection, etc. null = derived from chunks (no hierarchy). */
  level: number | null
}

export interface DocumentRecord {
  document_id: string
  filename: string
  document_name?: string | null
  description?: string | null
  page_count: number
  chunk_count: number
  // Bundle membership fields (bundle_id, bundle_role, role, description) have
  // moved to BundleDocumentEntry. A document can now belong to multiple bundles.
  has_toc?: boolean | null
}

export interface UploadAcceptedResponse {
  job_id: string
  document_id: string
  filename: string
}

export type IngestionJobStatus =
  | 'queued'
  | 'parsing'
  | 'chunking'
  | 'embedding'
  | 'storing'
  | 'complete'
  | 'error'

export interface IngestionJob {
  job_id: string
  document_id: string
  filename: string
  status: IngestionJobStatus
  stage_label: string
  progress: number   // 0 = unknown
  total: number      // 0 = unknown
  elapsed_seconds: number
  error: string | null
}

// ── Query scope ──────────────────────────────────────────────────────────────

/**
 * Discriminated union for scoping a query.
 * null (not this type) = no scope selected yet (show prompt in QueryBar).
 *
 * The `bundle_id` field on `document` and `documents` variants carries the
 * parent bundle context so that conversations can always be linked to their
 * bundle (rule 1 of the scope-tracking contract: bundle_id is always stored
 * on the conversation after the first message).
 */
export type QueryScope =
  | { type: 'all' }
  | { type: 'bundle'; bundle_id: string }
  | { type: 'document'; document_id: string; bundle_id: string }
  /** Explicit subset of documents within a bundle — multi-doc selection. */
  | { type: 'documents'; document_ids: string[]; bundle_id: string }

// ── Query ────────────────────────────────────────────────────────────────────

export interface SourceChunk {
  chunk_id: string
  document_id: string
  document_name: string
  page_numbers: number[]
  doc_page_numbers: string[] | null
  section_title: string | null
  text: string
  chunk_type: ChunkType
  /** 'pdf' for PDF documents, 'excel' for spreadsheet sources. Defaults to 'pdf'. */
  file_format?: 'pdf' | 'excel'
  /** Per-page bounding boxes for overlay support: { "page_num": [x0, y0, x1, y1] } in PDF points. */
  page_bboxes?: Record<string, [number, number, number, number]> | null
  /** Verbatim quote from the LLM — the 1–3 sentences that support the cited claim. */
  quoted_text?: string | null
  /** Bluebook citation metadata for the parent document (null = not yet extracted). */
  citation_metadata?: CitationMetadata | null
}

export interface QueryRequest {
  query: string
  document_id?: string | null
  bundle_id?: string | null
  n_results?: number
}

export interface UsageInfo {
  cost_usd: number
  prompt_tokens: number
  completion_tokens: number
  cache_read_tokens: number
  cache_write_1h_tokens: number
  cache_write_5m_tokens: number
  model?: string | null
}

export interface QueryResponse {
  answer: string
  sources: SourceChunk[]
  model: string
  query: string
  document_id: string | null
  bundle_id: string | null
  usage?: UsageInfo | null
}

// ── SSE Event payloads ────────────────────────────────────────────────────────

export interface SseSourcesEvent {
  type: 'sources'
  sources: SourceChunk[]
}

export interface SseTokenEvent {
  type: 'token'
  content: string
}

export interface SseDoneEvent {
  type: 'done'
}

/** Emitted after all tokens — contains only the excerpts Claude actually cited. */
export interface SseSourcesFilterEvent {
  type: 'sources_filter'
  sources: SourceChunk[]
}

/** Emitted when the LLM call fails mid-stream (e.g. API overload, rate limit). */
export interface SseErrorEvent {
  type: 'error'
  message: string
}

/** Agent: emitted when Claude calls a tool — before the tool executes. */
export interface SseToolCallEvent {
  type: 'tool_call'
  tool_name: string
  tool_input: Record<string, unknown>
}

/** Agent: emitted after a tool executes with its result summary. */
export interface SseToolResultEvent {
  type: 'tool_result'
  tool_name: string
  excerpt_count: number
  result_summary: string
}

/** Agent: emitted when max_turns is hit before a final answer is produced. */
export interface SseWarningEvent {
  type: 'warning'
  message: string
}

/**
 * Agent: emitted before each LLM call after at least one tool call has been
 * made. Signals that Claude is now composing its final answer (or deciding
 * whether to call more tools). The frontend shows a "Composing answer…"
 * indicator until a tool_call event (more tools) or token event (answer
 * arriving) dismisses it.
 */
export interface SseSynthesizingEvent {
  type: 'synthesizing'
}

/** Emitted after sources_filter — follow-up research questions. Only for Focused/Analytical tiers. */
export interface SseSuggestionsEvent {
  type: 'suggestions'
  items: string[]
}

/** Emitted after sources_filter when forced synthesis has remaining research gaps. */
export interface SseContinuationContextEvent {
  type: 'continuation_context'
  research_gaps: string[]
  prior_source_chunk_ids: string[]
  queries_run: string[]
  turns_used_prior: number
}

/** Emitted when agent hits max_turns on a continuation-eligible tier (Deep/Analytical). */
export interface SseMaxTurnsReachedEvent {
  type: 'max_turns_reached'
  prior_source_chunk_ids: string[]
  queries_run: string[]
  turns_used: number
  agent_messages?: Record<string, unknown>[]
  all_sources_json?: Record<string, unknown>[]
  trace_id?: string
}

/** Emitted after sources_filter, before done — always present. */
export interface SseUsageEvent {
  type: 'usage'
  cost_usd: number
  prompt_tokens: number
  completion_tokens: number
  cache_read_tokens: number
  cache_write_1h_tokens: number
  cache_write_5m_tokens: number
  model?: string | null
}

export type SseEvent =
  | SseSourcesEvent
  | SseTokenEvent
  | SseDoneEvent
  | SseSourcesFilterEvent
  | SseErrorEvent
  | SseToolCallEvent
  | SseToolResultEvent
  | SseWarningEvent
  | SseSynthesizingEvent
  | SseSuggestionsEvent
  | SseContinuationContextEvent
  | SseMaxTurnsReachedEvent
  | SseUsageEvent

// ── Agent ─────────────────────────────────────────────────────────────────────

/** One tool call made by the agent, with its result summary for the UI trace. */
export interface AgentToolCall {
  tool_name: string
  tool_input: Record<string, unknown>
  result_summary: string
}

/** Context for resuming an interrupted agent research loop. */
export interface ContinuationContext {
  research_gaps: string[]
  prior_source_chunk_ids: string[]
  queries_run: string[]
  turns_used_prior: number
  agent_messages?: Record<string, unknown>[]
  all_sources_json?: Record<string, unknown>[]
  trace_id?: string
}

export interface AgentRequest {
  query: string
  document_id?: string | null
  bundle_id?: string | null
  /** Explicit list of document IDs — used for multi-doc scope selections. */
  document_ids?: string[] | null
  /** Document IDs the user @-mentioned in the query — injected as retrieval hints. */
  mentioned_document_ids?: string[] | null
  max_turns?: number
  conversation_history?: Array<{ role: 'user' | 'assistant'; content: string }>
  /** Quality/cost tier — controls thoroughness vs speed. Defaults to 'focused'. */
  quality_tier?: QualityTier
  /** Resume from a prior forced synthesis — carries forward accumulated research state. */
  continuation_context?: ContinuationContext
  /** Skip research loop, go straight to synthesis from continuation sources. */
  synthesize_only?: boolean
}

export interface AgentResponse {
  answer: string
  sources: SourceChunk[]
  tool_calls: AgentToolCall[]
  model: string
  query: string
  document_id: string | null
  bundle_id?: string | null
  turns_used: number
  usage?: UsageInfo | null
}

// ── Feedback ─────────────────────────────────────────────────────────────────

export interface FeedbackRequest {
  query: string
  response: string
  rating: 'up' | 'down'
  document_id?: string | null
  bundle_id?: string | null
  flagged_answer?: string | null
  model?: string | null
}

/** Runtime config returned by GET /api/config. */
export interface AppConfig {
  enable_feedback: boolean
  voice_input_enabled: boolean
  show_cost_in_ui: boolean
  version: string
}

// ── Conversations ─────────────────────────────────────────────────────────────

export interface ConversationSummary {
  conversation_id: string
  title: string
  message_count: number
  last_message_at: string | null
  bundle_id: string | null
  bundle_title: string | null
  program: string | null
  summary: string | null
  summary_generated_at: string | null
  created_at: string
  /** ISO-8601 UTC. Set when the referenced bundle has been superseded. null if active. */
  bundle_superseded_at: string | null
  /** ISO-8601 UTC. superseded_at + retention days. null if active. */
  bundle_expires_at: string | null
}

export interface ConversationMessage {
  message_id: string
  conversation_id: string
  turn_index: number
  query: string
  answer: string | null
  sources: SourceChunk[] | null
  all_sources: SourceChunk[] | null
  tool_steps: Record<string, unknown>[] | null
  usage: Record<string, unknown> | null
  quality_tier: string | null
  model: string | null
  is_agent_mode: boolean
  warning: string | null
  created_at: string
}

export interface ConversationDetail {
  conversation_id: string
  title: string
  message_count: number
  bundle_id: string | null
  bundle_title: string | null
  program: string | null
  created_at: string
  updated_at: string
  messages: ConversationMessage[]
  summary?: string | null
  /** ISO-8601 UTC. Set when the referenced bundle has been superseded. null if active. */
  bundle_superseded_at?: string | null
  /** ISO-8601 UTC. superseded_at + retention days. null if active. */
  bundle_expires_at?: string | null
  summary_generated_at?: string | null
  /** Specific document subset active when conversation started. null = full bundle scope. */
  document_ids?: string[] | null
}

export interface ConversationListResponse {
  conversations: ConversationSummary[]
  total: number
  limit: number
}

// ── Errors ───────────────────────────────────────────────────────────────────

export interface ErrorResponse {
  error: string
  detail?: string
}
