import { fetchAuthSession } from '@aws-amplify/auth'
import { getBridgedToken } from './tokenBridge'

export async function getAccessToken(): Promise<string | null> {
  const bridged = getBridgedToken()
  if (bridged) return bridged
  try {
    const session = await fetchAuthSession()
    const token = session.tokens?.accessToken?.toString() ?? null
    if (!token) return null
    try {
      const payload = JSON.parse(atob(token.split('.')[1])) as { exp: number }
      if (payload.exp * 1000 <= Date.now()) {
        const refreshed = await fetchAuthSession({ forceRefresh: true })
        return refreshed.tokens?.accessToken?.toString() ?? null
      }
    } catch { /* use as-is */ }
    return token
  } catch { return null }
}
