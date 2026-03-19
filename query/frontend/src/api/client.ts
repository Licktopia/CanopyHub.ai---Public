/**
 * Axios base instance.
 *
 * baseURL "/api" means all requests go to /api/... which Vite's proxy
 * forwards to http://localhost:8000/api/... during development.
 *
 * Auth: fetches the JWT from the Amplify Cognito session (async,
 * auto-refreshes). On 401, attempts a token force-refresh and retries the
 * request once before redirecting to the landing page for re-login.
 *
 * The retry matters for long-running SSE streams (Deep/Analytical tiers can
 * take several minutes). The stream itself stays alive on the already-open
 * connection, but the follow-up appendMessage POST fires after streaming
 * completes — by then the 1-hour Cognito token may have expired. Without the
 * retry, the 401 silently discards the turn from the DB while the answer
 * remains visible in the UI.
 */
import axios from 'axios'
import { fetchAuthSession } from '@aws-amplify/auth'
import { LANDING_URL } from '@/auth/cognitoConfig'
import { getAccessToken } from '@/auth/getAccessToken'

/** Account ID to include in every request (set by AuthContext after profile fetch). */
let _activeAccountId: string | null = null

export function setActiveAccountId(accountId: string | null): void {
  _activeAccountId = accountId
}

const client = axios.create({
  baseURL: '/api',
  headers: {
    'Content-Type': 'application/json',
  },
})

client.interceptors.request.use(async (config) => {
  const accessToken = await getAccessToken()
  if (accessToken) {
    config.headers.Authorization = `Bearer ${accessToken}`
  }

  if (_activeAccountId) {
    config.headers['X-Account-Id'] = _activeAccountId
  }

  return config
})

client.interceptors.response.use(
  (res) => res,
  async (err) => {
    if (err.response?.status === 401) {
      // Attempt a one-shot token refresh and retry before giving up.
      // _retry guards against infinite loops if the refreshed token is also rejected.
      const config = err.config as Record<string, unknown> | undefined
      if (config && !config._retry) {
        config._retry = true
        try {
          const refreshed = await fetchAuthSession({ forceRefresh: true })
          const newToken = refreshed.tokens?.accessToken?.toString()
          if (newToken) {
            err.config.headers.Authorization = `Bearer ${newToken}`
            return client(err.config)
          }
        } catch {
          // Refresh failed — fall through to redirect
        }
      }
      window.location.href = `${LANDING_URL}?redirect=${encodeURIComponent(window.location.href)}#/login`
    }
    if (err.response?.data?.detail) {
      err.message = err.response.data.detail
    }
    return Promise.reject(err)
  },
)

export default client
