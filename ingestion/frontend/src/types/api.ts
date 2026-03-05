/**
 * TypeScript interfaces mirroring the backend Pydantic schemas (app/models/schemas.py).
 * Keep in sync with the backend when schemas change.
 */

export type DocumentType =
  | 'regional_haze_sip'
  | 'epa_proposal'
  | 'epa_final_rule'
  | 'rtc'
  | 'unknown'

export type BundleRole = 'master' | 'appendix' | 'supporting'

export interface BundleDocumentEntry {
  document_id: string
  filename: string
  bundle_role: BundleRole
  role: string | null
  description: string | null
}

export interface BundleRecord {
  bundle_id: string
  title: string
  created_at: string
  master_document_id: string | null
  documents: BundleDocumentEntry[]
}

export interface CreateBundleRequest {
  title: string
}

export interface AssignDocumentRequest {
  bundle_id: string
  bundle_role: BundleRole
  role?: string | null
  description?: string | null
}

export interface DocumentRecord {
  document_id: string
  filename: string
  document_name: string
  document_type: DocumentType
  page_count: number
  chunk_count: number
  bundle_id?: string | null
  bundle_role?: BundleRole | null
  role?: string | null
  description?: string | null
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
  progress: number
  total: number
  elapsed_seconds: number
  error: string | null
}
