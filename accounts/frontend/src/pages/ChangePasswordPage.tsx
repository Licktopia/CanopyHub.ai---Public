/**
 * Change password page for authenticated users.
 *
 * Uses Amplify's updatePassword() which requires the user to be signed in.
 * Accessed from the query/ingestion app sidebar via a link to the accounts app.
 */
import { useState, useEffect } from 'react'
import type { FormEvent } from 'react'
import { updatePassword, getCurrentUser } from 'aws-amplify/auth'
import type { Route } from '@/hooks/useHashRoute'
import { SIPSQUIRREL_URL } from '@/auth/cognitoConfig'

interface ChangePasswordPageProps {
  navigate: (to: Route) => void
}

export function ChangePasswordPage({ navigate }: ChangePasswordPageProps) {
  const [isAuthenticated, setIsAuthenticated] = useState<boolean | null>(null)
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState(false)
  const [isLoading, setIsLoading] = useState(false)

  // updatePassword() requires an active Amplify session on this origin.
  // The user may arrive from the query app (different port) without one.
  useEffect(() => {
    getCurrentUser()
      .then(() => setIsAuthenticated(true))
      .catch(() => setIsAuthenticated(false))
  }, [])

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    setError(null)

    if (newPassword !== confirmPassword) {
      setError('New passwords do not match.')
      return
    }

    setIsLoading(true)

    try {
      await updatePassword({ oldPassword: currentPassword, newPassword })
      setSuccess(true)
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Password change failed'
      if (message.includes('NotAuthorizedException')) {
        setError('Current password is incorrect.')
      } else if (message.includes('InvalidPasswordException')) {
        setError('New password must be at least 8 characters with uppercase, lowercase, number, and symbol.')
      } else if (message.includes('LimitExceededException')) {
        setError('Too many attempts. Please try again later.')
      } else {
        setError(message)
      }
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#faf8f4] px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 text-center">
          <img src="/logo.png" alt="" className="mx-auto mb-3 h-16 w-16 object-contain" />
          <h1 className="font-lora text-2xl font-bold text-[#3D1C02]">
            <span className="text-[#6B7A2A]">Change</span> Password
          </h1>
          <p className="mt-1 text-sm text-slate-500">Update your account password</p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          {isAuthenticated === null ? (
            <p className="text-center text-sm text-slate-500">Checking session...</p>
          ) : isAuthenticated === false ? (
            <div className="text-center space-y-4">
              <p className="text-sm text-slate-600">
                Please sign in first to change your password.
              </p>
              <button
                onClick={() => navigate('/login')}
                className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] transition-colors"
              >
                Sign In
              </button>
              <p className="text-xs text-slate-400">
                Or use{' '}
                <button onClick={() => navigate('/forgot-password')} className="text-[#6B7A2A] hover:text-[#5a6622]">
                  Forgot Password
                </button>{' '}
                to reset via email.
              </p>
            </div>
          ) : success ? (
            <div className="text-center space-y-4">
              <p className="text-sm text-green-700">Password changed successfully.</p>
              <button
                onClick={() => { window.location.href = SIPSQUIRREL_URL }}
                className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] transition-colors"
              >
                Back to SIP Squirrel
              </button>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label htmlFor="currentPassword" className="block text-sm font-medium text-slate-700">
                  Current Password
                </label>
                <input
                  id="currentPassword"
                  type="password"
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                  placeholder="Enter current password"
                  autoFocus
                  required
                />
              </div>

              <div>
                <label htmlFor="newPassword" className="block text-sm font-medium text-slate-700">
                  New Password
                </label>
                <input
                  id="newPassword"
                  type="password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                  placeholder="8+ chars, upper + lower + number + symbol"
                  required
                  minLength={8}
                />
                <p className="mt-1 text-xs text-slate-400">
                  At least 8 characters with uppercase, lowercase, number, and symbol
                </p>
              </div>

              <div>
                <label htmlFor="confirmPassword" className="block text-sm font-medium text-slate-700">
                  Confirm New Password
                </label>
                <input
                  id="confirmPassword"
                  type="password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                  placeholder="Re-enter new password"
                  required
                  minLength={8}
                />
              </div>

              {error && <p className="text-sm text-red-600">{error}</p>}

              <button
                type="submit"
                disabled={isLoading || !currentPassword || !newPassword || !confirmPassword}
                className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                {isLoading ? 'Changing...' : 'Change Password'}
              </button>
            </form>
          )}
        </div>

        <button
          onClick={() => { window.location.href = SIPSQUIRREL_URL }}
          className="mt-6 block w-full text-center text-xs text-slate-400 hover:text-slate-600 transition-colors"
        >
          Back to SIP Squirrel
        </button>
      </div>
    </div>
  )
}
