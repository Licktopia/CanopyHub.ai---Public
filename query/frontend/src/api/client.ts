/**
 * Axios base instance.
 *
 * baseURL "/api" means all requests go to /api/... which Vite's proxy
 * forwards to http://localhost:8000/api/... during development.
 *
 * Auth: fetches the JWT from the Amplify Cognito session (async,
 * auto-refreshes). On 401, redirects to the landing page for re-login.
 */
import axios from 'axios'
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
  (err) => {
    if (err.response?.status === 401) {
      window.location.href = `${LANDING_URL}?redirect=${encodeURIComponent(window.location.href)}#/login`
    }
    if (err.response?.data?.detail) {
      err.message = err.response.data.detail
    }
    return Promise.reject(err)
  },
)

export default client
