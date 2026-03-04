/**
 * Document library state: fetch documents and bundles.
 *
 * The query app is read-only — it scopes queries to documents/bundles but
 * does not upload, delete, or manage them. All mutations live in the
 * ingestion app (frontend-ingestion/).
 */
import { useState, useCallback } from 'react'
import type { BundleRecord, DocumentRecord } from '@/types/api'
import { listDocuments, listBundles } from '@/api/documents'

export interface UseDocuments {
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isLoading: boolean
  fetchDocuments: () => Promise<void>
  fetchBundles: () => Promise<void>
}

export function useDocuments(): UseDocuments {
  const [documents, setDocuments] = useState<DocumentRecord[]>([])
  const [bundles, setBundles] = useState<BundleRecord[]>([])
  const [isLoading, setIsLoading] = useState(false)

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

  return { documents, bundles, isLoading, fetchDocuments, fetchBundles }
}
