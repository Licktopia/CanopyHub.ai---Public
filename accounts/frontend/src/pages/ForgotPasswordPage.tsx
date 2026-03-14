/**
 * Forgot password flow — two steps:
 * 1. Enter email → Cognito sends a reset code
 * 2. Enter code + new password → reset complete → redirect to login
 */
import { useState } from 'react'
import type { FormEvent } from 'react'
import { resetPassword, confirmResetPassword } from 'aws-amplify/auth'
import type { Route } from '@/hooks/useHashRoute'

interface ForgotPasswordPageProps {
  navigate: (to: Route) => void
}

export function ForgotPasswordPage({ navigate }: ForgotPasswordPageProps) {
  const [step, setStep] = useState<'email' | 'reset'>('email')
  const [email, setEmail] = useState('')
  const [code, setCode] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)

  async function handleSendCode(e: FormEvent) {
    e.preventDefault()
    setIsLoading(true)
    setError(null)

    try {
      await resetPassword({ username: email })
      setStep('reset')
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to send reset code'
      if (message.includes('UserNotFoundException')) {
        setError('No account found with this email.')
      } else if (message.includes('LimitExceededException')) {
        setError('Too many attempts. Please try again later.')
      } else {
        setError(message)
      }
    } finally {
      setIsLoading(false)
    }
  }

  async function handleReset(e: FormEvent) {
    e.preventDefault()
    setIsLoading(true)
    setError(null)

    try {
      await confirmResetPassword({
        username: email,
        confirmationCode: code,
        newPassword,
      })
      navigate('/login')
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Password reset failed'
      if (message.includes('CodeMismatchException')) {
        setError('Invalid code. Please check and try again.')
      } else if (message.includes('ExpiredCodeException')) {
        setError('Code has expired. Go back and request a new one.')
      } else if (message.includes('InvalidPasswordException')) {
        setError('Password must be at least 8 characters with uppercase, lowercase, number, and symbol.')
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
          <img src="/logo.png" alt="" className="mx-auto mb-3 h-16 w-16 object-contain mix-blend-multiply" />
          <h1 className="font-lora text-2xl font-bold text-[#3D1C02]">
            <span className="text-[#6B7A2A]">Reset</span> Password
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            {step === 'email'
              ? 'Enter your email to receive a reset code'
              : `Enter the code sent to ${email}`}
          </p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          {step === 'email' ? (
            <form onSubmit={handleSendCode} className="space-y-4">
              <div>
                <label htmlFor="email" className="block text-sm font-medium text-slate-700">
                  Email
                </label>
                <input
                  id="email"
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                  placeholder="you@example.com"
                  autoFocus
                  required
                />
              </div>

              {error && <p className="text-sm text-red-600">{error}</p>}

              <button
                type="submit"
                disabled={isLoading || !email}
                className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                {isLoading ? 'Sending...' : 'Send Reset Code'}
              </button>
            </form>
          ) : (
            <form onSubmit={handleReset} className="space-y-4">
              <div>
                <label htmlFor="code" className="block text-sm font-medium text-slate-700">
                  Reset Code
                </label>
                <input
                  id="code"
                  type="text"
                  inputMode="numeric"
                  value={code}
                  onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-center text-lg tracking-[0.5em] text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                  placeholder="------"
                  autoFocus
                  required
                  maxLength={6}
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
              </div>

              {error && <p className="text-sm text-red-600">{error}</p>}

              <button
                type="submit"
                disabled={isLoading || code.length !== 6 || !newPassword}
                className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                {isLoading ? 'Resetting...' : 'Reset Password'}
              </button>
            </form>
          )}
        </div>

        <button
          onClick={() => navigate('/login')}
          className="mt-6 block w-full text-center text-xs text-slate-400 hover:text-slate-600 transition-colors"
        >
          Back to sign in
        </button>
      </div>
    </div>
  )
}
