/**
 * Document and Bundle CRUD API calls.
 * Mirrors the endpoints in app/api/documents_api.py and app/api/bundles_api.py.
 */
import type {
  AssignDocumentRequest,
  BundleRecord,
  CreateBundleRequest,
  DocumentRecord,
  DocumentSection,
  IngestionJob,
  UploadAcceptedResponse,
} from '@/types/api'
import client from './client'

// ── Documents ─────────────────────────────────────────────────────────────────

/** Fetch all indexed documents. */
export async function listDocuments(): Promise<DocumentRecord[]> {
  const res = await client.get<DocumentRecord[]>('/documents')
  return res.data
}

/**
 * Upload a PDF — returns immediately (202) with a job_id.
 * Poll getJobStatus() to track progress.
 */
export async function uploadDocument(
  file: File,
  documentName?: string,
  bundleId?: string | null,
  bundleRole?: string | null,
  role?: string | null,
  description?: string | null,
): Promise<UploadAcceptedResponse> {
  const form = new FormData()
  form.append('file', file)
  if (documentName) form.append('document_name', documentName)
  if (bundleId) form.append('bundle_id', bundleId)
  if (bundleRole) form.append('bundle_role', bundleRole)
  if (role) form.append('role', role)
  if (description) form.append('description', description)

  const res = await client.post<UploadAcceptedResponse>('/documents/upload', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return res.data
}

/** Poll the current state of a background ingestion job. */
export async function getJobStatus(jobId: string): Promise<IngestionJob> {
  const res = await client.get<IngestionJob>(`/documents/jobs/${jobId}`)
  return res.data
}

/** Delete a document and all its chunks from both stores. */
export async function deleteDocument(documentId: string): Promise<void> {
  await client.delete(`/documents/${documentId}`)
}

/** Assign a document to a bundle. */
export async function assignDocumentToBundle(
  documentId: string,
  req: AssignDocumentRequest,
): Promise<DocumentRecord> {
  const res = await client.put<DocumentRecord>(`/documents/${documentId}/bundle`, req)
  return res.data
}

/** Remove a document from its bundle (makes it standalone). */
export async function removeDocumentFromBundle(documentId: string): Promise<DocumentRecord> {
  const res = await client.delete<DocumentRecord>(`/documents/${documentId}/bundle`)
  return res.data
}

export async function getDocumentSections(documentId: string): Promise<DocumentSection[]> {
  const res = await client.get<DocumentSection[]>(`/documents/${documentId}/sections`)
  return res.data
}

// ── Bundles ───────────────────────────────────────────────────────────────────

/** Fetch all bundles with their member documents. */
export async function listBundles(): Promise<BundleRecord[]> {
  const res = await client.get<BundleRecord[]>('/bundles')
  return res.data
}

/** Fetch a single bundle by ID — works for archived and draft bundles too. */
export async function getBundle(bundleId: string): Promise<BundleRecord | null> {
  try {
    const res = await client.get<BundleRecord>(`/bundles/${bundleId}`)
    return res.data
  } catch {
    return null
  }
}

/** Create a new empty bundle. */
export async function createBundle(title: string, program: CreateBundleRequest['program']): Promise<BundleRecord> {
  const body: CreateBundleRequest = { title, program }
  const res = await client.post<BundleRecord>('/bundles', body)
  return res.data
}

/**
 * Delete a bundle.
 * @param deleteDocuments If true, also deletes all member documents from all stores.
 */
export async function deleteBundle(bundleId: string, deleteDocuments = false): Promise<void> {
  await client.delete(`/bundles/${bundleId}`, {
    params: { delete_documents: deleteDocuments },
  })
}
