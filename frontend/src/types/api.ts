/**
 * TypeScript interfaces mirroring the backend Pydantic schemas (app/models/schemas.py).
 * Keep in sync with the backend when schemas change.
 */

// ── Enums ────────────────────────────────────────────────────────────────────

export type DocumentType =
  | 'regional_haze_sip'
  | 'epa_proposal'
  | 'epa_final_rule'
  | 'rtc'
  | 'unknown'

export type ChunkType = 'text' | 'table' | 'table_description' | 'figure_description'

// ── Document Records ─────────────────────────────────────────────────────────

export interface DocumentRecord {
  document_id: string
  filename: string
  document_type: DocumentType
  page_count: number
  chunk_count: number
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
}

export interface QueryRequest {
  query: string
  document_id?: string | null
  template_key?: string | null
  template_params?: Record<string, string>
  n_results?: number
}

export interface QueryResponse {
  answer: string
  sources: SourceChunk[]
  model: string
  query: string
  document_id: string | null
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

export type SseEvent = SseSourcesEvent | SseTokenEvent | SseDoneEvent | SseSourcesFilterEvent | SseErrorEvent

// ── Errors ───────────────────────────────────────────────────────────────────

export interface ErrorResponse {
  error: string
  detail?: string
}
