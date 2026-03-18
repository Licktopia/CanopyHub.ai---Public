/**
 * Login page — email + password form.
 *
 * Uses Amplify's signIn() to authenticate against Cognito. On success,
 * redirects to sipsquirrel (or the URL from ?redirect= query param).
 */
import { useState, useEffect } from 'react'
import type { FormEvent } from 'react'
import { signIn, getCurrentUser } from 'aws-amplify/auth'
import type { Route } from '@/hooks/useHashRoute'
import { COGNITO_ENABLED, SIPSQUIRREL_URL } from '@/auth/cognitoConfig'
import { redirectWithTokens } from '@/auth/redirectWithTokens'

interface LoginPageProps {
  navigate: (to: Route) => void
}

export function LoginPage({ navigate }: LoginPageProps) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  // True while we check for an existing valid session — avoids flashing the form.
  const [checkingAuth, setCheckingAuth] = useState(true)

  // If user is already signed in (e.g. after confirmSignUp auto-sign-in), redirect immediately
  useEffect(() => {
    getCurrentUser()
      .then(() => {
        const params = new URLSearchParams(window.location.search)
        const redirect = params.get('redirect')
        void redirectWithTokens(redirect || SIPSQUIRREL_URL)
        // Keep checkingAuth=true so we stay on the spinner until the redirect fires
      })
      .catch(() => {
        // Not signed in — show the form
        setCheckingAuth(false)
      })
  }, [])

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (!COGNITO_ENABLED) {
      setError('Cognito is not configured. Set VITE_COGNITO_USER_POOL_ID and VITE_COGNITO_APP_CLIENT_ID.')
      return
    }

    setIsLoading(true)
    setError(null)

    try {
      const result = await signIn({
        username: email,
        password,
        options: { authFlowType: 'USER_PASSWORD_AUTH' },
      })

      if (result.isSignedIn) {
        // Check for redirect URL in query params
        const params = new URLSearchParams(window.location.search)
        const redirect = params.get('redirect')
        await redirectWithTokens(redirect || SIPSQUIRREL_URL)
        return
      } else if (result.nextStep?.signInStep === 'CONFIRM_SIGN_UP') {
        navigate('/verify')
      } else if (result.nextStep?.signInStep === 'CONFIRM_SIGN_IN_WITH_TOTP_CODE') {
        // MFA challenge — for now, show an error message directing to support
        setError('MFA verification required. Please enter your authenticator code.')
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Sign in failed'
      if (message.includes('UserNotFoundException') || message.includes('NotAuthorizedException')) {
        setError('Invalid email or password.')
      } else if (message.includes('UserNotConfirmedException')) {
        navigate('/verify')
      } else {
        setError(message)
      }
    } finally {
      setIsLoading(false)
    }
  }

  if (checkingAuth) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#faf8f4]">
        <div className="flex flex-col items-center gap-3">
          <img src="/logo.png" alt="" className="h-12 w-12 object-contain mix-blend-multiply opacity-80" />
          <svg className="h-5 w-5 animate-spin text-[#6B7A2A]" fill="none" viewBox="0 0 24 24">
            <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
            <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
          </svg>
        </div>
      </div>
    )
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#faf8f4] px-4">
      <div className="w-full max-w-sm">
        {/* Header */}
        <div className="mb-8 text-center">
          <img src="/logo.png" alt="" className="mx-auto mb-3 h-16 w-16 object-contain mix-blend-multiply" />
          <h1 className="font-lora text-2xl font-bold text-[#3D1C02]">
            <span className="text-[#6B7A2A]">Canopy</span> Hub
          </h1>
          <p className="mt-1 text-sm text-slate-500">Sign in to your account</p>
        </div>

        {/* Form */}
        <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <form onSubmit={handleSubmit} className="space-y-4">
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

            <div>
              <label htmlFor="password" className="block text-sm font-medium text-slate-700">
                Password
              </label>
              <input
                id="password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                placeholder="Enter password"
                required
              />
            </div>

            {error && <p className="text-sm text-red-600">{error}</p>}

            <button
              type="submit"
              disabled={isLoading || !email || !password}
              className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {isLoading ? 'Signing in...' : 'Sign In'}
            </button>
          </form>

          <div className="mt-4 space-y-2 text-center text-sm">
            <button
              onClick={() => navigate('/forgot-password')}
              className="text-[#6B7A2A] hover:text-[#5a6622] transition-colors"
            >
              Forgot password?
            </button>
          </div>
        </div>

        <p className="mt-4 text-center text-sm text-slate-500">
          Don't have an account?{' '}
          <button onClick={() => navigate('/signup')} className="font-medium text-[#6B7A2A] hover:text-[#5a6622]">
            Create one
          </button>
        </p>

        <button
          onClick={() => navigate('/')}
          className="mt-6 block w-full text-center text-xs text-slate-400 hover:text-slate-600 transition-colors"
        >
          Back to home
        </button>
      </div>
    </div>
  )
}
