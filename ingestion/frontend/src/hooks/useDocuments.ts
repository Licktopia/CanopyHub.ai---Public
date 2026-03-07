/**
 * Document library + Bundle state: fetch, upload, delete, and manage bundles.
 *
 * Upload flow:
 *   1. POST /documents/upload → 202 with {job_id, document_id}
 *   2. Poll GET /documents/jobs/{job_id} every 2 s
 *   3. Expose ingestionJob so the upload component can render stage + progress bar
 *   4. On complete/error → fetchDocuments() + fetchBundles() to refresh the list
 */
import { useState, useCallback, useRef } from 'react'
import type {
  AssignDocumentRequest,
  BundleRecord,
  BundleRole,
  DocumentRecord,
  DocumentType,
  IngestionJob,
} from '@/types/api'
import {
  listDocuments,
  uploadDocument,
  deleteDocument,
  updateDocument as apiUpdateDocument,
  getJobStatus,
  listBundles,
  createBundle as apiCreateBundle,
  deleteBundle as apiDeleteBundle,
  updateBundle as apiUpdateBundle,
  assignDocumentToBundle,
  removeDocumentFromBundle,
} from '@/api/documents'

const POLL_INTERVAL_MS = 2000

export interface UseDocuments {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  isUploading: boolean
  isFileSending: boolean
  ingestionJob: IngestionJob | null
  uploadError: string | null
  fetchDocuments: () => Promise<void>
  fetchBundles: () => Promise<void>
  upload: (
    file: File,
    name?: string,
    type?: DocumentType,
    bundleId?: string | null,
    bundleRole?: BundleRole | null,
    role?: string | null,
    description?: string | null,
  ) => Promise<void>
  remove: (id: string) => Promise<void>
  createBundle: (title: string) => Promise<BundleRecord>
  removeBundle: (bundleId: string, deleteDocuments: boolean) => Promise<void>
  updateDocumentName: (documentId: string, fields: { document_name?: string; role?: string; description?: string }) => Promise<void>
  updateBundleTitle: (bundleId: string, title: string) => Promise<void>
  assignToBundle: (documentId: string, req: AssignDocumentRequest) => Promise<void>
  removeFromBundle: (documentId: string) => Promise<void>
}

export function useDocuments(): UseDocuments {
  const [documents, setDocuments] = useState<DocumentRecord[]>([])
  const [bundles, setBundles] = useState<BundleRecord[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [isFileSending, setIsFileSending] = useState(false)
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

  const fetchBundles = useCallback(async () => {
    try {
      const buns = await listBundles()
      setBundles(buns)
    } catch (err) {
      console.error('Failed to fetch bundles:', err)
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
            const [docs, buns] = await Promise.all([listDocuments(), listBundles()])
            setDocuments(docs)
            setBundles(buns)
          } else if (job.status === 'error') {
            stopPolling()
            setUploadError(job.error ?? 'Ingestion failed')
          } else {
            pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS)
          }
        } catch (err) {
          console.error('Job poll failed:', err)
          pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS)
        }
      }
      pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS)
    },
    [stopPolling],
  )

  const upload = useCallback(
    async (
      file: File,
      name?: string,
      type?: DocumentType,
      bundleId?: string | null,
      bundleRole?: BundleRole | null,
      role?: string | null,
      description?: string | null,
    ) => {
      stopPolling()
      setUploadError(null)
      setIsFileSending(true)

      try {
        const accepted = await uploadDocument(file, name, type, bundleId, bundleRole, role, description)
        setIsFileSending(false)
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
        setIsFileSending(false)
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
      const buns = await listBundles()
      setBundles(buns)
    } catch (err) {
      console.error('Failed to delete document:', err)
    }
  }, [])

  const createBundle = useCallback(async (title: string): Promise<BundleRecord> => {
    const bundle = await apiCreateBundle(title)
    setBundles((prev) => [...prev, bundle])
    return bundle
  }, [])

  const removeBundle = useCallback(async (bundleId: string, deleteDocuments: boolean) => {
    await apiDeleteBundle(bundleId, deleteDocuments)
    const [docs, buns] = await Promise.all([listDocuments(), listBundles()])
    setDocuments(docs)
    setBundles(buns)
  }, [])

  const updateDocumentName = useCallback(
    async (documentId: string, fields: { document_name?: string; role?: string; description?: string }) => {
      const updatedDoc = await apiUpdateDocument(documentId, fields)
      setDocuments((prev) => prev.map((d) => d.document_id === documentId ? updatedDoc : d))
    },
    [],
  )

  const updateBundleTitle = useCallback(async (bundleId: string, title: string) => {
    const updatedBundle = await apiUpdateBundle(bundleId, title)
    setBundles((prev) => prev.map((b) => b.bundle_id === bundleId ? updatedBundle : b))
  }, [])

  const assignToBundle = useCallback(
    async (documentId: string, req: AssignDocumentRequest) => {
      const updatedDoc = await assignDocumentToBundle(documentId, req)
      setDocuments((prev) => prev.map((d) => d.document_id === documentId ? updatedDoc : d))
      try {
        const [docs, buns] = await Promise.all([listDocuments(), listBundles()])
        setDocuments(docs)
        setBundles(buns)
      } catch (err) {
        console.error('Failed to refresh after bundle assignment:', err)
      }
    },
    [],
  )

  const removeFromBundle = useCallback(async (documentId: string) => {
    const updatedDoc = await removeDocumentFromBundle(documentId)
    setDocuments((prev) => prev.map((d) => d.document_id === documentId ? updatedDoc : d))
    try {
      const [docs, buns] = await Promise.all([listDocuments(), listBundles()])
      setDocuments(docs)
      setBundles(buns)
    } catch (err) {
      console.error('Failed to refresh after removing from bundle:', err)
    }
  }, [])

  return {
    documents,
    bundles,
    isLoading,
    isUploading,
    isFileSending,
    ingestionJob,
    uploadError,
    fetchDocuments,
    fetchBundles,
    upload,
    remove,
    createBundle,
    removeBundle,
    updateDocumentName,
    updateBundleTitle,
    assignToBundle,
    removeFromBundle,
  }
}
