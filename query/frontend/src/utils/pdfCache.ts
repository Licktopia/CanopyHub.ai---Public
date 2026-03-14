/**
 * pdfCache — in-memory blob cache for PDF files.
 *
 * react-pdf accepts a blob object URL just like an HTTP URL, but blob URLs
 * are served from memory rather than the network. This means:
 *
 *   - First load of a document: one network fetch → blob stored in cache.
 *   - Every subsequent load of the same document: served instantly from cache,
 *     zero network round trips.
 *
 * The cache lives for the lifetime of the browser tab. It is intentionally
 * not persisted to IndexedDB / localStorage because the JWT token gating means
 * the cached binary is already scoped to this session, and large binary blobs
 * in storage quotas cause their own problems.
 */
import { getAccessToken } from '@/auth/getAccessToken'

/** documentId → object URL for the cached PDF blob. */
const cache = new Map<string, string>()
/** In-flight fetches — prevents duplicate requests for the same document. */
const inflight = new Map<string, Promise<string>>()

/**
 * Returns a blob object URL for the given document, fetching once if needed.
 * Concurrent calls for the same documentId share the same fetch promise.
 */
export async function getPdfBlobUrl(documentId: string): Promise<string> {
  const cached = cache.get(documentId)
  if (cached) return cached

  const existing = inflight.get(documentId)
  if (existing) return existing

  const promise = getAccessToken()
    .then((token) => token ?? '')
    .then((token) => fetch(`/api/documents/${documentId}/file`, {
      headers: { Authorization: `Bearer ${token}` },
    }))
    .then((resp) => {
      if (!resp.ok) throw new Error(`PDF fetch failed: ${resp.status}`)
      return resp.blob()
    })
    .then((blob) => {
      const url = URL.createObjectURL(blob)
      cache.set(documentId, url)
      inflight.delete(documentId)
      return url
    })
    .catch((err) => {
      inflight.delete(documentId)
      throw err
    })

  inflight.set(documentId, promise)
  return promise
}

/**
 * Fire-and-forget prefetch. Errors are swallowed — a prefetch failure is not
 * user-visible; the viewer will re-fetch on demand if the cache is empty.
 */
export function prefetchPdf(documentId: string): void {
  if (!cache.has(documentId) && !inflight.has(documentId)) {
    getPdfBlobUrl(documentId).catch(() => {
      /* prefetch failures are silent */
    })
  }
}
