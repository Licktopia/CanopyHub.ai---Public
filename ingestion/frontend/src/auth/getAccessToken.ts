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
    return session.tokens?.accessToken?.toString() ?? null
  } catch {
    return null
  }
}
