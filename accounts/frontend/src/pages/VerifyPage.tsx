/**
 * Email verification page — enter the 6-digit code sent by Cognito.
 *
 * After successful verification, auto-signs in and redirects to sipsquirrel
 * with tokens in the URL hash (for cross-origin local dev).
 */
import { useState } from 'react'
import type { FormEvent } from 'react'
import { confirmSignUp, resendSignUpCode, signIn } from 'aws-amplify/auth'
import type { Route } from '@/hooks/useHashRoute'
import { SIPSQUIRREL_URL } from '@/auth/cognitoConfig'
import { redirectWithTokens } from '@/auth/redirectWithTokens'

interface VerifyPageProps {
  navigate: (to: Route) => void
}

export function VerifyPage({ navigate }: VerifyPageProps) {
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [resent, setResent] = useState(false)

  const email = sessionStorage.getItem('verify_email') ?? ''

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (!email) {
      setError('Email not found. Please sign up again.')
      return
    }

    setIsLoading(true)
    setError(null)

    try {
      await confirmSignUp({ username: email, confirmationCode: code })

      // Read password before clearing sessionStorage
      const password = sessionStorage.getItem('verify_password') ?? ''
      sessionStorage.removeItem('verify_email')
      sessionStorage.removeItem('verify_password')

      // Sign in immediately after verification and redirect with tokens
      if (password) {
        try {
          const result = await signIn({
            username: email,
            password,
            options: { authFlowType: 'USER_PASSWORD_AUTH' },
          })
          if (result.isSignedIn) {
            await redirectWithTokens(SIPSQUIRREL_URL)
            return
          }
        } catch (signInErr) {
          // If already authenticated (confirmSignUp auto-sign-in), redirect with tokens
          if (signInErr instanceof Error && signInErr.message.includes('UserAlreadyAuthenticatedException')) {
            await redirectWithTokens(SIPSQUIRREL_URL)
            return
          }
          // Other errors — fall through to login page
        }
      }
      navigate('/login')
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Verification failed'
      if (message.includes('CodeMismatchException')) {
        setError('Invalid code. Please check and try again.')
      } else if (message.includes('ExpiredCodeException')) {
        setError('Code has expired. Click "Resend code" to get a new one.')
      } else {
        setError(message)
      }
    } finally {
      setIsLoading(false)
    }
  }

  async function handleResend() {
    if (!email) return
    try {
      await resendSignUpCode({ username: email })
      setResent(true)
      setError(null)
      setTimeout(() => setResent(false), 5000)
    } catch {
      setError('Failed to resend code. Please try again.')
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#faf8f4] px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 text-center">
          <img src="/logo.png" alt="" className="mx-auto mb-3 h-16 w-16 object-contain mix-blend-multiply" />
          <h1 className="font-lora text-2xl font-bold text-[#3D1C02]">
            <span className="text-[#6B7A2A]">Verify</span> Your Email
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            {email
              ? <>We sent a verification code to <strong className="text-slate-700">{email}</strong></>
              : 'Enter the verification code from your email'}
          </p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label htmlFor="code" className="block text-sm font-medium text-slate-700">
                Verification Code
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

            {error && <p className="text-sm text-red-600">{error}</p>}
            {resent && <p className="text-sm text-green-600">Code resent! Check your email.</p>}

            <button
              type="submit"
              disabled={isLoading || code.length !== 6}
              className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {isLoading ? 'Verifying...' : 'Verify Email'}
            </button>
          </form>

          <div className="mt-4 text-center">
            <button
              onClick={handleResend}
              className="text-sm text-[#6B7A2A] hover:text-[#5a6622] transition-colors"
            >
              Resend code
            </button>
          </div>
        </div>

        <button
          onClick={() => navigate('/signup')}
          className="mt-6 block w-full text-center text-xs text-slate-400 hover:text-slate-600 transition-colors"
        >
          Back to sign up
        </button>
      </div>
    </div>
  )
}
