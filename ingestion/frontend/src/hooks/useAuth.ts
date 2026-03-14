/**
 * Authentication hook — Cognito only.
 *
 * Checks bridged tokens first (cross-origin local dev), then Amplify session.
 * Redirects to landing page if unauthenticated.
 */
import { useState, useEffect, useCallback } from 'react'
import { signOut } from '@aws-amplify/auth'
import { LANDING_URL } from '@/auth/cognitoConfig'
import { clearBridgedTokens } from '@/auth/tokenBridge'
import { getAccessToken } from '@/auth/getAccessToken'

interface AuthState {
  isAuthenticated: boolean
  isLoading: boolean
  token: string | null
  logout: () => void
}

export function useAuth(): AuthState {
  const [token, setToken] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(true)

  useEffect(() => {
    async function checkSession() {
      const accessToken = await getAccessToken()
      if (accessToken) {
        setToken(accessToken)
      }
      // Don't redirect — let the app show its own access-denied UI
      setIsLoading(false)
    }

    checkSession()
  }, [])

  const logout = useCallback(() => {
    clearBridgedTokens()
    signOut().catch(() => {}).finally(() => {
      window.location.href = LANDING_URL
    })
  }, [])

  return { isAuthenticated: token !== null, isLoading, token, logout }
}
