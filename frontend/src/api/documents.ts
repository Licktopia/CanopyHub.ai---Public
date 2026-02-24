/**
 * Document CRUD API calls.
 * Mirrors the endpoints in app/api/documents_api.py.
 */
import type { DocumentRecord, IngestionJob, UploadAcceptedResponse, DocumentType } from '@/types/api'
import client from './client'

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
  documentType: DocumentType = 'unknown',
): Promise<UploadAcceptedResponse> {
  const form = new FormData()
  form.append('file', file)
  if (documentName) form.append('document_name', documentName)
  form.append('document_type', documentType)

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
