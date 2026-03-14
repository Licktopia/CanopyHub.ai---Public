/**
 * AuthContext — provides user profile and account info after authentication.
 *
 * After the Cognito session is established, this context fetches the user's
 * profile from GET /api/me and provides:
 *   - user profile (username, email, is_document_manager, tutorial_completed)
 *   - active account ID (auto-selected for V1, switcher later)
 *   - logout function
 *
 * Sets the active account ID on both client.ts and streaming.ts so every
 * API request includes the X-Account-Id header.
 */
import { createContext, useContext, useEffect, useState, useCallback } from 'react'
import type { ReactNode } from 'react'
import client, { setActiveAccountId } from '@/api/client'
import { setStreamingAccountId } from '@/api/streaming'

interface UserProfile {
  user_id: string
  email: string
  username: string | null
  is_document_manager: boolean
  tutorial_completed: boolean
  accounts: { account_id: string; account_name: string; role: string }[]
}

interface AuthContextValue {
  user: UserProfile | null
  isLoadingProfile: boolean
  logout: () => void
  /** Update tutorial_completed server-side and locally. */
  markTutorialCompleted: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

interface AuthProviderProps {
  children: ReactNode
  logout: () => void
}

export function AuthProvider({ children, logout }: AuthProviderProps) {
  const [user, setUser] = useState<UserProfile | null>(null)
  const [isLoadingProfile, setIsLoadingProfile] = useState(true)

  useEffect(() => {
    fetchProfile()
  }, [])

  async function fetchProfile() {
    try {
      const res = await client.get<UserProfile>('/me')
      const profile = res.data
      setUser(profile)

      // Auto-select the first account (V1: users belong to one account)
      const accountId = profile.accounts[0]?.account_id ?? null
      setActiveAccountId(accountId)
      setStreamingAccountId(accountId)
    } catch {
      // Profile fetch failed — user may not exist yet (auto-provisioned on next request)
      // or the backend may be down. Leave user as null.
    } finally {
      setIsLoadingProfile(false)
    }
  }

  const markTutorialCompleted = useCallback(async () => {
    try {
      await client.patch('/me', { tutorial_completed: true })
      setUser((prev) => prev ? { ...prev, tutorial_completed: true } : prev)
    } catch {
      // Best-effort — tutorial flag will sync on next login
    }
  }, [])

  return (
    <AuthContext.Provider value={{ user, isLoadingProfile, logout, markTutorialCompleted }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useUser(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useUser must be used within <AuthProvider>')
  return ctx
}
