import { useState, useEffect } from 'react'
import { fetchAuthSession } from '@aws-amplify/auth'
import { LANDING_URL } from '@/auth/cognitoConfig'
import { getBridgedToken } from '@/auth/tokenBridge'
import client, { setActiveAccountId } from '@/api/client'

interface UserProfile {
  user_id: string
  email: string
  username: string | null
  is_document_manager: boolean
  accounts: { account_id: string; account_name: string; role: string }[]
}

interface AuthState {
  isAuthenticated: boolean
  isLoading: boolean
  user: UserProfile | null
}

function redirectToLogin() {
  window.location.href = `${LANDING_URL}?redirect=${encodeURIComponent(window.location.href)}#/login`
}

export function useAuth(): AuthState {
  const [isLoading, setIsLoading] = useState(true)
  const [user, setUser] = useState<UserProfile | null>(null)

  useEffect(() => {
    checkSessionAndFetchProfile()
  }, [])

  async function checkSessionAndFetchProfile() {
    // Check bridged tokens first
    const bridgedToken = getBridgedToken()
    if (!bridgedToken) {
      try {
        const session = await fetchAuthSession()
        if (!session.tokens?.accessToken) {
          redirectToLogin()
          return
        }
      } catch {
        redirectToLogin()
        return
      }
    }

    // Fetch user profile
    try {
      const res = await client.get<UserProfile>('/me')
      const profile = res.data
      setUser(profile)
      setActiveAccountId(profile.accounts[0]?.account_id ?? null)

      // Dashboard requires document_manager role
      if (!profile.is_document_manager) {
        // Redirect non-managers back to the query app
        const queryUrl = import.meta.env.VITE_QUERY_URL ?? 'http://localhost:5173'
        window.location.href = queryUrl
        return
      }
    } catch {
      redirectToLogin()
      return
    }

    setIsLoading(false)
  }

  return { isAuthenticated: !!user, isLoading, user }
}
