/**
 * Document and Bundle CRUD API calls.
 * Mirrors the endpoints in app/api/documents_api.py and app/api/bundles_api.py.
 */
import type {
  AssignDocumentRequest,
  BundleRecord,
  CitationMetadata,
  CreateBundleRequest,
  DocumentRecord,
  DocumentSection,
  IngestionJob,
  QualitySignalDismissal,
  SupersedeBundleRequest,
  UploadAcceptedResponse,
} from '@/types/api'
import client from './client'

// ── Documents ─────────────────────────────────────────────────────────────────

export async function listDocuments(): Promise<DocumentRecord[]> {
  const res = await client.get<DocumentRecord[]>('/documents')
  return res.data
}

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

export async function getJobStatus(jobId: string): Promise<IngestionJob> {
  const res = await client.get<IngestionJob>(`/documents/jobs/${jobId}`)
  return res.data
}

export async function cancelJob(jobId: string): Promise<void> {
  await client.post(`/documents/jobs/${jobId}/cancel`)
}

export async function retryJob(jobId: string): Promise<UploadAcceptedResponse> {
  const res = await client.post<UploadAcceptedResponse>(`/documents/jobs/${jobId}/retry`)
  return res.data
}

export async function deleteDocument(documentId: string): Promise<void> {
  await client.delete(`/documents/${documentId}`)
}

export async function updateDocument(
  documentId: string,
  fields: { document_name?: string },
): Promise<DocumentRecord> {
  const res = await client.patch<DocumentRecord>(`/documents/${documentId}`, fields)
  return res.data
}

export async function assignDocumentToBundle(
  documentId: string,
  req: AssignDocumentRequest,
): Promise<DocumentRecord> {
  const res = await client.put<DocumentRecord>(`/documents/${documentId}/bundle`, req)
  return res.data
}

export async function removeDocumentFromBundle(documentId: string): Promise<DocumentRecord> {
  const res = await client.delete<DocumentRecord>(`/documents/${documentId}/bundle`)
  return res.data
}

export async function updateDocumentQualityNotes(
  documentId: string,
  signals: Record<string, QualitySignalDismissal>,
): Promise<DocumentRecord> {
  const res = await client.patch<DocumentRecord>(`/documents/${documentId}/quality`, { signals })
  return res.data
}

export async function updateCitationMetadata(
  documentId: string,
  metadata: CitationMetadata,
): Promise<DocumentRecord> {
  const res = await client.patch<DocumentRecord>(`/documents/${documentId}/citation-metadata`, metadata)
  return res.data
}

export async function getDocumentSections(documentId: string): Promise<DocumentSection[]> {
  const res = await client.get<DocumentSection[]>(`/documents/${documentId}/sections`)
  return res.data
}

// ── Bundles ───────────────────────────────────────────────────────────────────

export async function listBundles(includeDrafts = false, includeSuperseded = false): Promise<BundleRecord[]> {
  const res = await client.get<BundleRecord[]>('/bundles', {
    params: { include_drafts: includeDrafts, include_superseded: includeSuperseded },
  })
  return res.data
}

export async function createBundle(
  title: string,
  program: CreateBundleRequest['program'],
  isDraft = false,
  predecessorBundleId?: string,
): Promise<BundleRecord> {
  const body: CreateBundleRequest = { title, program, is_draft: isDraft, predecessor_bundle_id: predecessorBundleId ?? null }
  const res = await client.post<BundleRecord>('/bundles', body)
  return res.data
}

export async function promoteBundle(bundleId: string): Promise<BundleRecord> {
  const res = await client.post<BundleRecord>(`/bundles/${bundleId}/promote`)
  return res.data
}

export async function deleteBundle(bundleId: string, deleteDocuments = false): Promise<void> {
  await client.delete(`/bundles/${bundleId}`, {
    params: { delete_documents: deleteDocuments },
  })
}

export async function updateBundle(bundleId: string, title: string): Promise<BundleRecord> {
  const res = await client.patch<BundleRecord>(`/bundles/${bundleId}`, { title })
  return res.data
}

export async function supersedeBundle(oldBundleId: string, newBundleId: string): Promise<BundleRecord> {
  const body: SupersedeBundleRequest = { superseded_by: newBundleId }
  const res = await client.post<BundleRecord>(`/bundles/${oldBundleId}/supersede`, body)
  return res.data
}
