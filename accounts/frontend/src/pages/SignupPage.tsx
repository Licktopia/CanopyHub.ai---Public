/**
 * Signup page — email + password + name form.
 *
 * Uses Amplify's signUp() to create a Cognito account. On success,
 * redirects to the verify page for email confirmation code entry.
 */
import { useState } from 'react'
import type { FormEvent } from 'react'
import { signUp } from 'aws-amplify/auth'
import type { Route } from '@/hooks/useHashRoute'
import { COGNITO_ENABLED } from '@/auth/cognitoConfig'

interface SignupPageProps {
  navigate: (to: Route) => void
}

export function SignupPage({ navigate }: SignupPageProps) {
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (!COGNITO_ENABLED) {
      setError('Cognito is not configured.')
      return
    }

    setIsLoading(true)
    setError(null)

    try {
      const result = await signUp({
        username: email,
        password,
        options: {
          userAttributes: {
            email,
            name,
          },
        },
      })

      if (result.nextStep?.signUpStep === 'CONFIRM_SIGN_UP') {
        // Store email + password for the verify page to auto-sign-in after confirmation
        sessionStorage.setItem('verify_email', email)
        sessionStorage.setItem('verify_password', password)
        navigate('/verify')
      } else if (result.isSignUpComplete) {
        // Auto-confirmed (unlikely with email verification enabled)
        navigate('/login')
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Sign up failed'
      if (message.includes('UsernameExistsException')) {
        setError('An account with this email already exists.')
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
        {/* Header */}
        <div className="mb-8 text-center">
          <img src="/logo.png" alt="" className="mx-auto mb-3 h-16 w-16 object-contain mix-blend-multiply" />
          <h1 className="font-lora text-2xl font-bold text-[#3D1C02]">
            <span className="text-[#6B7A2A]">Canopy</span> Hub
          </h1>
          <p className="mt-1 text-sm text-slate-500">Create your account</p>
        </div>

        {/* Form */}
        <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label htmlFor="name" className="block text-sm font-medium text-slate-700">
                Username
              </label>
              <input
                id="name"
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:border-[#6B7A2A]/60 focus:outline-none focus:ring-1 focus:ring-[#6B7A2A]/30"
                placeholder="Choose a username"
                required
              />
            </div>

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
                placeholder="8+ chars, upper + lower + number + symbol"
                required
                minLength={8}
              />
              <p className="mt-1 text-xs text-slate-400">
                At least 8 characters with uppercase, lowercase, number, and symbol
              </p>
            </div>

            {error && <p className="text-sm text-red-600">{error}</p>}

            <button
              type="submit"
              disabled={isLoading || !name || !email || !password}
              className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {isLoading ? 'Creating account...' : 'Create Account'}
            </button>
          </form>
        </div>

        <p className="mt-4 text-center text-sm text-slate-500">
          Already have an account?{' '}
          <button onClick={() => navigate('/login')} className="font-medium text-[#6B7A2A] hover:text-[#5a6622]">
            Sign in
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
