/**
 * TypeScript interfaces mirroring the backend Pydantic schemas (app/models/schemas.py).
 * Keep in sync with the backend when schemas change.
 */

export type BundleRole = 'master' | 'appendix' | 'supporting'

export interface BundleDocumentEntry {
  document_id: string
  filename: string
  bundle_role: BundleRole
  role: string | null
  description: string | null
}

export type ProgramType = 'regional_haze' | 'naaqs'

export const PROGRAM_LABELS: Record<ProgramType, string> = {
  regional_haze: 'Regional Haze',
  naaqs: 'NAAQS',
}

export interface BundleRecord {
  bundle_id: string
  title: string
  created_at: string
  master_document_id: string | null
  documents: BundleDocumentEntry[]
  program: ProgramType
  version: number
  superseded_at: string | null
  superseded_by: string | null
  is_draft: boolean
  predecessor_bundle_id: string | null
}

export interface SupersedeBundleRequest {
  superseded_by: string
}

export interface CreateBundleRequest {
  title: string
  program: ProgramType
  is_draft?: boolean
  predecessor_bundle_id?: string | null
}

export interface AssignDocumentRequest {
  bundle_id: string
  bundle_role: BundleRole
  role?: string | null
  description?: string | null
}

/** Document type for Bluebook legal citation formatting. */
export type CitationType = 'federal_register' | 'cfr' | 'state_sip' | 'report' | 'unknown'

export interface FederalRegisterCitation {
  volume: number
  start_page: number
  end_page: number | null
  date: string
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
  date: string
  fr_approval_cite: string | null
}

export interface ReportCitation {
  author: string
  title: string
  date: string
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

export interface QualitySignalDismissal {
  dismissed: boolean
  note: string
}

export interface QualityNotesUpdate {
  signals: Record<string, QualitySignalDismissal>
}

export interface DocumentRecord {
  document_id: string
  filename: string
  document_name: string
  description?: string | null
  page_count: number
  chunk_count: number
  // Bundle membership (bundle_id, bundle_role, role, description) has moved to
  // BundleDocumentEntry. A document can now belong to multiple bundles.
  // Ingestion quality signals (nullable — null if not yet computed)
  has_toc?: boolean | null
  table_count?: number | null
  avg_chars_per_chunk?: number | null
  section_title_coverage?: number | null
  vision_chunk_count?: number | null
  figure_extraction_error_count?: number | null
  entity_count?: number | null
  quality_notes?: Record<string, QualitySignalDismissal>
  citation_metadata?: CitationMetadata | null
}

export interface DocumentSection {
  section_title: string
  start_page: number
  end_page: number
  start_doc_page: string | null
  end_doc_page: string | null
  /** Hierarchy depth: 1 = top-level, 2 = subsection, etc. null = derived from chunks (no hierarchy). */
  level: number | null
}

export interface UploadAcceptedResponse {
  job_id: string
  document_id: string
  filename: string
}

export type IngestionJobStatus =
  | 'sending'   // file is being HTTP-uploaded (client-side only)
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
  progress: number
  total: number
  elapsed_seconds: number
  error: string | null
  started_at?: string  // ISO timestamp, set client-side at upload time
}
