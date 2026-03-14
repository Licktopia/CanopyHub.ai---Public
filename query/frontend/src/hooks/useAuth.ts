/**
 * Authentication hook — Cognito only.
 *
 * On mount, checks for a valid Cognito session via fetchAuthSession().
 * Not authenticated -> redirect to landing page login.
 * Authenticated -> provides the JWT access token.
 * Token refresh is handled automatically by Amplify.
 * logout() -> Amplify signOut() + redirect to landing page.
 */
import { useState, useEffect, useCallback } from 'react'
import { fetchAuthSession, signOut } from '@aws-amplify/auth'
import { LANDING_URL } from '@/auth/cognitoConfig'
import { getBridgedToken, clearBridgedTokens } from '@/auth/tokenBridge'

interface AuthState {
  isAuthenticated: boolean
  isLoading: boolean
  token: string | null
  logout: () => void
}

function redirectToLogin() {
  const currentUrl = window.location.href
  window.location.href = `${LANDING_URL}?redirect=${encodeURIComponent(currentUrl)}#/login`
}

export function useAuth(): AuthState {
  const [token, setToken] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(true)

  useEffect(() => {
    async function checkSession() {
      // Check bridged tokens first (cross-origin local dev)
      const bridgedToken = getBridgedToken()
      if (bridgedToken) {
        setToken(bridgedToken)
        setIsLoading(false)
        return
      }

      // Fall back to Amplify session (production, same-domain)
      try {
        const session = await fetchAuthSession()
        const accessToken = session.tokens?.accessToken?.toString()
        if (accessToken) {
          setToken(accessToken)
        } else {
          redirectToLogin()
        }
      } catch {
        redirectToLogin()
      } finally {
        setIsLoading(false)
      }
    }

    checkSession()
  }, [])

  const logout = useCallback(() => {
    clearBridgedTokens()
    // Redirect to the landing page's #/logout route so signOut() is called in
    // that origin (the real Cognito session lives there, not here).
    window.location.href = `${LANDING_URL}#/logout`
  }, [])

  return { isAuthenticated: token !== null, isLoading, token, logout }
}
