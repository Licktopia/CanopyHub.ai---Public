/**
 * Unified access token getter — checks bridged tokens first (local dev),
 * then falls back to Amplify's fetchAuthSession (production).
 */
import { fetchAuthSession } from '@aws-amplify/auth'
import { getBridgedToken } from './tokenBridge'

export async function getAccessToken(): Promise<string | null> {
  // Cross-origin bridged token (local dev)
  const bridged = getBridgedToken()
  if (bridged) return bridged

  // Amplify session (production, same-domain)
  try {
    const session = await fetchAuthSession()
    const token = session.tokens?.accessToken?.toString() ?? null
    if (!token) return null

    // Defensive check: Amplify should auto-refresh expired tokens, but after
    // long idle periods (e.g. laptop sleep) the in-memory session can be stale.
    // If the token is already expired, force a refresh rather than sending a
    // token the backend will reject with 401.
    try {
      const payload = JSON.parse(atob(token.split('.')[1])) as { exp: number }
      if (payload.exp * 1000 <= Date.now()) {
        const refreshed = await fetchAuthSession({ forceRefresh: true })
        return refreshed.tokens?.accessToken?.toString() ?? null
      }
    } catch {
      // Can't inspect token — use as-is; the backend will validate
    }

    return token
  } catch {
    return null
  }
}
