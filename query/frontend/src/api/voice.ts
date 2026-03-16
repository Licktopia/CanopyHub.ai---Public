/**
 * Voice input API — GET /api/voice/token.
 *
 * Fetches a short-lived Deepgram token and assembled keyterm list from the
 * backend. The token is used by useVoiceInput to open a WebSocket directly
 * to Deepgram Nova-3 — audio never passes through our backend.
 */
import client from './client'

export interface VoiceTokenResponse {
  token: string
  expires_in: number
  keyterms: string[]
}

/**
 * Request a short-lived Deepgram token for browser-direct WebSocket streaming.
 *
 * @param documentId  - Optional single-document scope for dynamic keyterm assembly.
 * @param bundleId    - Optional bundle scope for dynamic keyterm assembly.
 * @param documentIds - Optional multi-document scope (merged abbreviations).
 */
export async function fetchVoiceToken(
  documentId?: string,
  bundleId?: string,
  documentIds?: string[],
): Promise<VoiceTokenResponse> {
  // axios serializes repeated params correctly when given an array,
  // but the backend expects document_ids as repeated query params.
  // Use URLSearchParams to build them manually.
  const params = new URLSearchParams()
  if (documentId) params.set('document_id', documentId)
  if (bundleId) params.set('bundle_id', bundleId)
  if (documentIds?.length) {
    for (const id of documentIds) params.append('document_ids', id)
  }

  const response = await client.get<VoiceTokenResponse>(`/voice/token?${params.toString()}`)
  return response.data
}
