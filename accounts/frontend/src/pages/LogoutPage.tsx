/**
 * Logout page — signs the user out of Cognito and redirects to login.
 *
 * This page exists so that other apps (e.g. SIP Squirrel) can trigger a full
 * sign-out by redirecting here. Because each app runs on a different origin in
 * local dev, calling signOut() in the query app only clears that app's
 * localStorage — the Amplify session on the landing page's origin remains
 * active. Redirecting to #/logout ensures signOut() is called in THIS origin,
 * where the real Cognito session lives.
 */
import { useEffect } from 'react'
import { signOut } from 'aws-amplify/auth'
import type { Route } from '@/hooks/useHashRoute'

interface LogoutPageProps {
  navigate: (to: Route) => void
}

export function LogoutPage({ navigate }: LogoutPageProps) {
  useEffect(() => {
    signOut()
      .catch(() => {})
      .finally(() => navigate('/login'))
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="flex h-screen items-center justify-center bg-[#faf8f4]">
      <div className="text-center">
        <img src="/logo.png" alt="" className="mx-auto mb-4 h-16 w-16 object-contain mix-blend-multiply animate-pulse" />
        <p className="text-sm text-slate-400">Signing out...</p>
      </div>
    </div>
  )
}
