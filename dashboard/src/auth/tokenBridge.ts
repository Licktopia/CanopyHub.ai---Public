const ACCESS_TOKEN_KEY = 'sip_bridge_access_token'
const ID_TOKEN_KEY = 'sip_bridge_id_token'

export function receiveTokensFromUrl(): boolean {
  const hash = window.location.hash
  if (!hash.includes('access_token=')) return false
  const params = new URLSearchParams(hash.slice(1))
  const accessToken = params.get('access_token')
  const idToken = params.get('id_token')
  if (!accessToken || !idToken) return false
  localStorage.setItem(ACCESS_TOKEN_KEY, accessToken)
  localStorage.setItem(ID_TOKEN_KEY, idToken)
  history.replaceState(null, '', window.location.pathname + window.location.search)
  return true
}

export function getBridgedToken(): string | null {
  const token = localStorage.getItem(ACCESS_TOKEN_KEY)
  if (!token) return null
  try {
    const payload = JSON.parse(atob(token.split('.')[1]))
    if (payload.exp * 1000 > Date.now()) return token
  } catch { /* invalid */ }
  clearBridgedTokens()
  return null
}

export function clearBridgedTokens(): void {
  localStorage.removeItem(ACCESS_TOKEN_KEY)
  localStorage.removeItem(ID_TOKEN_KEY)
}
