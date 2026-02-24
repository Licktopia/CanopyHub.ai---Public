/**
 * Document library state: fetch, upload, and delete documents.
 *
 * Upload flow:
 *   1. POST /documents/upload → 202 with {job_id, document_id}
 *   2. Poll GET /documents/jobs/{job_id} every 2 s
 *   3. Expose ingestionJob so DocumentUpload can render stage + progress bar
 *   4. On complete/error → fetchDocuments() to refresh the sidebar list
 */
import { useState, useCallback, useRef } from 'react'
import type { DocumentRecord, DocumentType, IngestionJob } from '@/types/api'
import { listDocuments, uploadDocument, deleteDocument, getJobStatus } from '@/api/documents'

const POLL_INTERVAL_MS = 2000

export interface UseDocuments {
  documents: DocumentRecord[]
  isLoading: boolean
  isUploading: boolean
  ingestionJob: IngestionJob | null
  uploadError: string | null
  fetchDocuments: () => Promise<void>
  upload: (file: File, name?: string, type?: DocumentType) => Promise<void>
  remove: (id: string) => Promise<void>
}

export function useDocuments(): UseDocuments {
  const [documents, setDocuments] = useState<DocumentRecord[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [ingestionJob, setIngestionJob] = useState<IngestionJob | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const isUploading =
    ingestionJob !== null &&
    ingestionJob.status !== 'complete' &&
    ingestionJob.status !== 'error'

  const fetchDocuments = useCallback(async () => {
    setIsLoading(true)
    try {
      const docs = await listDocuments()
      setDocuments(docs)
    } catch (err) {
      console.error('Failed to fetch documents:', err)
    } finally {
      setIsLoading(false)
    }
  }, [])

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearTimeout(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }, [])

  const startPolling = useCallback(
    (jobId: string) => {
      const poll = async () => {
        try {
          const job = await getJobStatus(jobId)
          setIngestionJob(job)

          if (job.status === 'complete') {
            stopPolling()
            // Refresh document list now that the doc is searchable
            const docs = await listDocuments()
            setDocuments(docs)
          } else if (job.status === 'error') {
            stopPolling()
            setUploadError(job.error ?? 'Ingestion failed')
          } else {
            // Still running — schedule next poll
            pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS)
          }
        } catch (err) {
          // Network error — keep polling; backend may be temporarily busy
          console.error('Job poll failed:', err)
          pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS)
        }
      }
      pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS)
    },
    [stopPolling],
  )

  const upload = useCallback(
    async (file: File, name?: string, type?: DocumentType) => {
      stopPolling()
      setUploadError(null)

      try {
        const accepted = await uploadDocument(file, name, type)
        // Seed the job state immediately so the UI shows "Queued" right away
        setIngestionJob({
          job_id: accepted.job_id,
          document_id: accepted.document_id,
          filename: accepted.filename,
          status: 'queued',
          stage_label: 'Queued',
          progress: 0,
          total: 0,
          elapsed_seconds: 0,
          error: null,
        })
        startPolling(accepted.job_id)
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Upload failed'
        setUploadError(message)
        setIngestionJob(null)
      }
    },
    [startPolling, stopPolling],
  )

  const remove = useCallback(async (id: string) => {
    try {
      await deleteDocument(id)
      setDocuments((prev) => prev.filter((d) => d.document_id !== id))
    } catch (err) {
      console.error('Failed to delete document:', err)
    }
  }, [])

  return {
    documents,
    isLoading,
    isUploading,
    ingestionJob,
    uploadError,
    fetchDocuments,
    upload,
    remove,
  }
}
