/**
 * Axios base instance.
 *
 * baseURL "/api" means all requests go to /api/... which Vite's proxy
 * forwards to http://localhost:8000/api/... during development.
 *
 * Auth: reads the JWT from localStorage and attaches it as a Bearer token on
 * every request. On 401, clears the stored token and reloads so App.tsx shows
 * the login page.
 */
import axios from 'axios'

export const TOKEN_KEY = 'sip_token'

const client = axios.create({
  baseURL: '/api',
  headers: {
    'Content-Type': 'application/json',
  },
})

client.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY)
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

client.interceptors.response.use(
  (res) => res,
  (err) => {
    if (err.response?.status === 401) {
      localStorage.removeItem(TOKEN_KEY)
      window.location.reload()
    }
    if (err.response?.data?.detail) {
      err.message = err.response.data.detail
    }
    return Promise.reject(err)
  },
)

export default client
