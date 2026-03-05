import { useState } from 'react'
import axios from 'axios'
import { TOKEN_KEY } from '@/api/client'

export function useAuth() {
  const [token, setToken] = useState<string | null>(() => localStorage.getItem(TOKEN_KEY))
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)

  async function login(password: string): Promise<void> {
    setIsLoading(true)
    setError(null)
    try {
      const res = await axios.post<{ access_token: string }>('/api/auth/login', { password })
      const t = res.data.access_token
      localStorage.setItem(TOKEN_KEY, t)
      setToken(t)
    } catch (err) {
      setError(axios.isAxiosError(err) ? (err.response?.data?.detail ?? err.message) : 'Login failed')
    } finally {
      setIsLoading(false)
    }
  }

  function logout(): void {
    localStorage.removeItem(TOKEN_KEY)
    setToken(null)
  }

  return { isAuthenticated: token !== null, login, logout, error, isLoading }
}
