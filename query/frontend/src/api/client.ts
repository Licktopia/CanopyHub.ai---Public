/**
 * Axios base instance.
 *
 * baseURL "/api" means all requests go to /api/... which Vite's proxy
 * forwards to http://localhost:8000/api/... during development.
 *
 * The response interceptor extracts FastAPI's `detail` field from error
 * bodies so callers get a human-readable message rather than a generic
 * axios error string.
 */
import axios from 'axios'

const client = axios.create({
  baseURL: '/api',
  headers: {
    'Content-Type': 'application/json',
  },
})

client.interceptors.response.use(
  (res) => res,
  (err) => {
    if (err.response?.data?.detail) {
      err.message = err.response.data.detail
    }
    return Promise.reject(err)
  },
)

export default client
