import axios from 'axios'
import { fetchAuthSession } from '@aws-amplify/auth'
import { LANDING_URL } from '@/auth/cognitoConfig'
import { getAccessToken } from '@/auth/getAccessToken'

let _activeAccountId: string | null = null

export function setActiveAccountId(accountId: string | null): void {
  _activeAccountId = accountId
}

const client = axios.create({
  baseURL: '/api',
  headers: { 'Content-Type': 'application/json' },
})

client.interceptors.request.use(async (config) => {
  const accessToken = await getAccessToken()
  if (accessToken) config.headers.Authorization = `Bearer ${accessToken}`
  if (_activeAccountId) config.headers['X-Account-Id'] = _activeAccountId
  return config
})

client.interceptors.response.use(
  (res) => res,
  async (err) => {
    if (err.response?.status === 401) {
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
        } catch { /* fall through */ }
      }
      window.location.href = `${LANDING_URL}?redirect=${encodeURIComponent(window.location.href)}#/login`
    }
    return Promise.reject(err)
  },
)

export default client
