/**
 * Document library + Bundle state: fetch, upload, delete, and manage bundles.
 *
 * Upload flow (multi-job):
 *   1. POST /documents/upload → 202 with {job_id, document_id}
 *      - While uploading: job entry with status='sending' in jobs map
 *   2. On response: replace sending entry with real job entry, start polling
 *   3. Poll GET /documents/jobs/{job_id} every 2 s (independent per job)
 *   4. On complete/error: stop polling, refresh document list
 *   5. Jobs stay visible until explicitly dismissed via dismissJob()
 *
 * Persistence:
 *   Job IDs are written to localStorage on creation and removed on dismiss.
 *   On mount, any stored jobs < 24h old are restored and re-polled so progress
 *   survives a page refresh.
 */
import { useState, useCallback, useRef, useEffect } from 'react'
import type {
  AssignDocumentRequest,
  BundleRecord,
  BundleRole,
  CitationMetadata,
  DocumentRecord,
  IngestionJob,
  ProgramType,
  QualitySignalDismissal,
} from '@/types/api'
import {
  listDocuments,
  uploadDocument,
  deleteDocument,
  updateDocument as apiUpdateDocument,
  getJobStatus,
  cancelJob as apiCancelJob,
  retryJob as apiRetryJob,
  listBundles,
  createBundle as apiCreateBundle,
  deleteBundle as apiDeleteBundle,
  updateBundle as apiUpdateBundle,
  supersedeBundle as apiSupersedeBundle,
  promoteBundle as apiPromoteBundle,
  assignDocumentToBundle,
  removeDocumentFromBundle,
  updateDocumentQualityNotes,
  updateCitationMetadata as apiUpdateCitationMetadata,
} from '@/api/documents'

const POLL_INTERVAL_MS = 2000
const MAX_ACTIVE_JOBS = 5  // max non-terminal jobs allowed at once
const JOB_STORAGE_KEY = 'sip_ingestion_jobs'
const JOB_TTL_MS = 24 * 60 * 60 * 1000  // 24h — matches Celery result_expires

// ── localStorage helpers ───────────────────────────────────────────────────────

interface StoredJob {
  jobId: string
  filename: string
  startedAt: string
}

function loadStoredJobs(): StoredJob[] {
  try {
    const raw = localStorage.getItem(JOB_STORAGE_KEY)
    if (!raw) return []
    const jobs: StoredJob[] = JSON.parse(raw)
    const cutoff = Date.now() - JOB_TTL_MS
    return jobs.filter(j => new Date(j.startedAt).getTime() > cutoff)
  } catch {
    return []
  }
}

function saveStoredJobs(jobs: StoredJob[]): void {
  try {
    localStorage.setItem(JOB_STORAGE_KEY, JSON.stringify(jobs))
  } catch {
    // localStorage may be unavailable (private browsing, storage quota)
  }
}

// ── Hook interface ─────────────────────────────────────────────────────────────

export interface UseDocuments {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  isUploading: boolean
  activeJobCount: number
  jobs: Map<string, IngestionJob>
  fetchDocuments: () => Promise<void>
  fetchBundles: () => Promise<void>
  upload: (
    file: File,
    name?: string,
    bundleId?: string | null,
    bundleRole?: BundleRole | null,
    role?: string | null,
    description?: string | null,
  ) => Promise<void>
  dismissJob: (jobId: string) => void
  cancelJob: (jobId: string) => Promise<void>
  retryJob: (jobId: string) => Promise<void>
  remove: (id: string) => Promise<void>
  createBundle: (title: string, program: ProgramType, isDraft?: boolean, predecessorBundleId?: string) => Promise<BundleRecord>
  removeBundle: (bundleId: string, deleteDocuments: boolean) => Promise<void>
  promoteBundle: (bundleId: string) => Promise<BundleRecord>
  updateDocumentName: (documentId: string, fields: { document_name?: string; description?: string }) => Promise<void>
  updateBundleTitle: (bundleId: string, title: string) => Promise<void>
  supersedeBundle: (oldBundleId: string, newBundleId: string) => Promise<BundleRecord>
  assignToBundle: (documentId: string, req: AssignDocumentRequest) => Promise<void>
  removeFromBundle: (documentId: string) => Promise<void>
  updateQualityNotes: (documentId: string, signals: Record<string, QualitySignalDismissal>) => Promise<void>
  updateCitationMetadata: (documentId: string, metadata: CitationMetadata) => Promise<void>
}

// ── Hook implementation ────────────────────────────────────────────────────────

export function useDocuments(): UseDocuments {
  const [documents, setDocuments] = useState<DocumentRecord[]>([])
  const [bundles, setBundles] = useState<BundleRecord[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [jobs, setJobs] = useState<Map<string, IngestionJob>>(new Map())

  // One timer per job — keyed by job_id (or temp sending ID).
  const pollTimers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map())

  // Stable ref so mount effect can call startJobPolling without stale closure.
  const startJobPollingRef = useRef<(jobId: string) => void>(() => {})

  const isUploading = [...jobs.values()].some(
    j => j.status !== 'complete' && j.status !== 'error',
  )
  const activeJobCount = [...jobs.values()].filter(
    j => j.status !== 'complete' && j.status !== 'error',
  ).length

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
      const buns = await listBundles(true)  // include_drafts=true for ingestion UI
      setBundles(buns)
    } catch (err) {
      console.error('Failed to fetch bundles:', err)
    }
  }, [])

  const stopJobPolling = useCallback((jobId: string) => {
    const timer = pollTimers.current.get(jobId)
    if (timer !== undefined) {
      clearTimeout(timer)
      pollTimers.current.delete(jobId)
    }
  }, [])

  const startJobPolling = useCallback(
    (jobId: string) => {
      const poll = async () => {
        try {
          const job = await getJobStatus(jobId)
          // Merge backend data, preserving client-side fields (started_at).
          setJobs(prev => {
            const existing = prev.get(jobId)
            if (!existing) return prev
            const next = new Map(prev)
            next.set(jobId, { ...existing, ...job, started_at: existing.started_at })
            return next
          })

          if (job.status === 'complete') {
            stopJobPolling(jobId)
            const [docs, buns] = await Promise.all([listDocuments(), listBundles(true)])
            setDocuments(docs)
            setBundles(buns)
          } else if (job.status === 'error') {
            stopJobPolling(jobId)
          } else {
            pollTimers.current.set(jobId, setTimeout(poll, POLL_INTERVAL_MS))
          }
        } catch (err) {
          console.error(`Job poll failed for ${jobId}:`, err)
          pollTimers.current.set(jobId, setTimeout(poll, POLL_INTERVAL_MS))
        }
      }
      pollTimers.current.set(jobId, setTimeout(poll, POLL_INTERVAL_MS))
    },
    [stopJobPolling],
  )

  // Keep ref in sync so the mount effect always has the latest version.
  useEffect(() => {
    startJobPollingRef.current = startJobPolling
  }, [startJobPolling])

  // Restore in-flight jobs from localStorage on mount.
  useEffect(() => {
    const stored = loadStoredJobs()
    if (stored.length === 0) return

    const restored = new Map<string, IngestionJob>()
    for (const { jobId, filename, startedAt } of stored) {
      restored.set(jobId, {
        job_id: jobId,
        document_id: '',
        filename,
        status: 'queued',
        stage_label: 'Restoring…',
        progress: 0,
        total: 0,
        elapsed_seconds: 0,
        error: null,
        started_at: startedAt,
      })
      startJobPollingRef.current(jobId)
    }
    setJobs(restored)
  }, []) // intentionally empty — run once on mount only

  // Clear all timers on unmount.
  useEffect(() => {
    return () => {
      for (const timer of pollTimers.current.values()) clearTimeout(timer)
    }
  }, [])

  const dismissJob = useCallback(
    (jobId: string) => {
      stopJobPolling(jobId)
      setJobs(prev => {
        const next = new Map(prev)
        next.delete(jobId)
        return next
      })
      saveStoredJobs(loadStoredJobs().filter(j => j.jobId !== jobId))
    },
    [stopJobPolling],
  )

  const cancelJob = useCallback(
    async (jobId: string) => {
      stopJobPolling(jobId)
      try {
        await apiCancelJob(jobId)
      } catch (err) {
        console.error(`Failed to cancel job ${jobId}:`, err)
      }
      // Immediately mark as error in local state so the UI updates.
      setJobs(prev => {
        const existing = prev.get(jobId)
        if (!existing) return prev
        const next = new Map(prev)
        next.set(jobId, {
          ...existing,
          status: 'error',
          stage_label: 'Cancelled',
          error: 'Cancelled by user',
        })
        return next
      })
    },
    [stopJobPolling],
  )

  const retryJob = useCallback(
    async (jobId: string) => {
      stopJobPolling(jobId)
      try {
        const accepted = await apiRetryJob(jobId)

        // Remove the old job entry and add the new one.
        setJobs(prev => {
          const oldJob = prev.get(jobId)
          const next = new Map(prev)
          next.delete(jobId)
          next.set(accepted.job_id, {
            job_id: accepted.job_id,
            document_id: accepted.document_id,
            filename: accepted.filename,
            status: 'queued',
            stage_label: 'Queued (retry)',
            progress: 0,
            total: 0,
            elapsed_seconds: 0,
            error: null,
            started_at: oldJob?.started_at ?? new Date().toISOString(),
          })
          return next
        })

        // Update localStorage: remove old, add new.
        const stored = loadStoredJobs().filter(j => j.jobId !== jobId)
        stored.push({
          jobId: accepted.job_id,
          filename: accepted.filename,
          startedAt: new Date().toISOString(),
        })
        saveStoredJobs(stored)

        startJobPolling(accepted.job_id)
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Retry failed'
        setJobs(prev => {
          const existing = prev.get(jobId)
          if (!existing) return prev
          const next = new Map(prev)
          next.set(jobId, { ...existing, status: 'error', error: message })
          return next
        })
      }
    },
    [stopJobPolling, startJobPolling],
  )

  const upload = useCallback(
    async (
      file: File,
      name?: string,
      bundleId?: string | null,
      bundleRole?: BundleRole | null,
      role?: string | null,
      description?: string | null,
    ) => {
      if (activeJobCount >= MAX_ACTIVE_JOBS) return  // queue full — UI should block this

      const tempId = `sending-${crypto.randomUUID()}`
      const startedAt = new Date().toISOString()

      // Show file as "sending" immediately so the user sees feedback.
      setJobs(prev => {
        const next = new Map(prev)
        next.set(tempId, {
          job_id: tempId,
          document_id: '',
          filename: file.name,
          status: 'sending',
          stage_label: 'Sending…',
          progress: 0,
          total: 0,
          elapsed_seconds: 0,
          error: null,
          started_at: startedAt,
        })
        return next
      })

      try {
        const accepted = await uploadDocument(file, name, bundleId, bundleRole, role, description)

        // Replace temp entry with the real job returned by the server.
        setJobs(prev => {
          const next = new Map(prev)
          next.delete(tempId)
          next.set(accepted.job_id, {
            job_id: accepted.job_id,
            document_id: accepted.document_id,
            filename: accepted.filename,
            status: 'queued',
            stage_label: 'Queued',
            progress: 0,
            total: 0,
            elapsed_seconds: 0,
            error: null,
            started_at: startedAt,
          })
          return next
        })

        // Persist so the job survives a page refresh.
        const stored = loadStoredJobs()
        stored.push({ jobId: accepted.job_id, filename: accepted.filename, startedAt })
        saveStoredJobs(stored)

        startJobPolling(accepted.job_id)
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Upload failed'
        setJobs(prev => {
          const existing = prev.get(tempId)
          if (!existing) return prev
          const next = new Map(prev)
          next.set(tempId, { ...existing, status: 'error', stage_label: 'Failed', error: message })
          return next
        })
      }
    },
    [activeJobCount, startJobPolling],
  )

  const remove = useCallback(async (id: string) => {
    try {
      await deleteDocument(id)
      setDocuments(prev => prev.filter(d => d.document_id !== id))
      const buns = await listBundles(true)
      setBundles(buns)
    } catch (err) {
      console.error('Failed to delete document:', err)
    }
  }, [])

  const createBundle = useCallback(async (
    title: string,
    program: ProgramType,
    isDraft = false,
    predecessorBundleId?: string,
  ): Promise<BundleRecord> => {
    const bundle = await apiCreateBundle(title, program, isDraft, predecessorBundleId)
    setBundles(prev => [...prev, bundle])
    return bundle
  }, [])

  const promoteBundle = useCallback(async (bundleId: string): Promise<BundleRecord> => {
    const promoted = await apiPromoteBundle(bundleId)
    // Refresh full bundle list: predecessor is now superseded, draft is now live.
    const buns = await listBundles(true)
    setBundles(buns)
    return promoted
  }, [])

  const removeBundle = useCallback(async (bundleId: string, deleteDocuments: boolean) => {
    await apiDeleteBundle(bundleId, deleteDocuments)
    const [docs, buns] = await Promise.all([listDocuments(), listBundles(true)])
    setDocuments(docs)
    setBundles(buns)
  }, [])

  const updateDocumentName = useCallback(
    async (documentId: string, fields: { document_name?: string; description?: string }) => {
      const updatedDoc = await apiUpdateDocument(documentId, fields)
      setDocuments(prev => prev.map(d => d.document_id === documentId ? updatedDoc : d))
    },
    [],
  )

  const supersedeBundle = useCallback(async (oldBundleId: string, newBundleId: string): Promise<BundleRecord> => {
    const updatedBundle = await apiSupersedeBundle(oldBundleId, newBundleId)
    setBundles(prev => prev.map(b => b.bundle_id === oldBundleId ? updatedBundle : b))
    return updatedBundle
  }, [])

  const updateBundleTitle = useCallback(async (bundleId: string, title: string) => {
    const updatedBundle = await apiUpdateBundle(bundleId, title)
    setBundles(prev => prev.map(b => b.bundle_id === bundleId ? updatedBundle : b))
  }, [])

  const assignToBundle = useCallback(
    async (documentId: string, req: AssignDocumentRequest) => {
      const updatedDoc = await assignDocumentToBundle(documentId, req)
      setDocuments(prev => prev.map(d => d.document_id === documentId ? updatedDoc : d))
      try {
        const [docs, buns] = await Promise.all([listDocuments(), listBundles(true)])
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
    setDocuments(prev => prev.map(d => d.document_id === documentId ? updatedDoc : d))
    try {
      const [docs, buns] = await Promise.all([listDocuments(), listBundles(true)])
      setDocuments(docs)
      setBundles(buns)
    } catch (err) {
      console.error('Failed to refresh after removing from bundle:', err)
    }
  }, [])

  const updateQualityNotes = useCallback(
    async (documentId: string, signals: Record<string, QualitySignalDismissal>) => {
      const updatedDoc = await updateDocumentQualityNotes(documentId, signals)
      setDocuments(prev => prev.map(d => d.document_id === documentId ? updatedDoc : d))
    },
    [],
  )

  const updateCitationMetadata = useCallback(
    async (documentId: string, metadata: CitationMetadata) => {
      const updatedDoc = await apiUpdateCitationMetadata(documentId, metadata)
      setDocuments(prev => prev.map(d => d.document_id === documentId ? updatedDoc : d))
    },
    [],
  )

  return {
    documents,
    bundles,
    isLoading,
    isUploading,
    activeJobCount,
    jobs,
    fetchDocuments,
    fetchBundles,
    upload,
    dismissJob,
    cancelJob,
    retryJob,
    remove,
    createBundle,
    removeBundle,
    promoteBundle,
    updateDocumentName,
    updateBundleTitle,
    supersedeBundle,
    assignToBundle,
    removeFromBundle,
    updateQualityNotes,
    updateCitationMetadata,
  }
}
