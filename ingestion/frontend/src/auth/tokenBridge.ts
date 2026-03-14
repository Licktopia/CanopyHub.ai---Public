/**
 * Cross-origin token bridge for local development.
 *
 * In local dev, the accounts app (port 5175) and ingestion app (port 5174)
 * run on different origins, so localStorage is isolated. After sign-in
 * on the accounts app, tokens are passed via URL hash fragment to the
 * ingestion app, which stores them under custom keys.
 *
 * All code that needs an auth token should call getBridgedToken() first,
 * falling back to Amplify's fetchAuthSession() for production (same-domain).
 */

const ACCESS_TOKEN_KEY = 'sip_bridge_access_token'
const ID_TOKEN_KEY = 'sip_bridge_id_token'

/**
 * Check URL hash for tokens from the accounts app redirect.
 * If found, store them and clean the URL.
 */
export function receiveTokensFromUrl(): boolean {
  const hash = window.location.hash
  if (!hash.includes('access_token=')) return false

  const params = new URLSearchParams(hash.slice(1))
  const accessToken = params.get('access_token')
  const idToken = params.get('id_token')

  if (!accessToken || !idToken) return false

  localStorage.setItem(ACCESS_TOKEN_KEY, accessToken)
  localStorage.setItem(ID_TOKEN_KEY, idToken)

  // Clean the URL
  history.replaceState(null, '', window.location.pathname + window.location.search)
  return true
}

/**
 * Get the bridged access token if it exists and isn't expired.
 */
export function getBridgedToken(): string | null {
  const token = localStorage.getItem(ACCESS_TOKEN_KEY)
  if (!token) return null

  try {
    const payload = JSON.parse(atob(token.split('.')[1]))
    if (payload.exp * 1000 > Date.now()) return token
  } catch {
    // Invalid token
  }

  // Expired or invalid
  clearBridgedTokens()
  return null
}

export function clearBridgedTokens(): void {
  localStorage.removeItem(ACCESS_TOKEN_KEY)
  localStorage.removeItem(ID_TOKEN_KEY)
}
