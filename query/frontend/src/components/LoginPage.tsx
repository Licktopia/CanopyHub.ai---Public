import { useState, type FormEvent } from 'react'

interface LoginPageProps {
  login: (password: string) => Promise<void>
  error: string | null
  isLoading: boolean
}

export function LoginPage({ login, error, isLoading }: LoginPageProps) {
  const [password, setPassword] = useState('')

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    await login(password)
  }

  return (
    <div className="flex h-screen items-center justify-center bg-[#faf8f4]">
      <div className="w-full max-w-sm rounded-xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="mb-6 text-center">
          <img src="/logo.png" alt="SIP Squirrel" className="mx-auto mb-3 h-16 w-16 object-contain mix-blend-multiply" />
          <h1 className="font-lora text-2xl font-bold text-[#3D1C02]">
            <span className="text-[#6B7A2A]">SIP</span> Squirrel
          </h1>
          <p className="mt-1 text-sm text-slate-500">Environmental law research assistant</p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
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
              autoFocus
              required
            />
          </div>

          {error && (
            <p className="text-sm text-red-600">{error}</p>
          )}

          <button
            type="submit"
            disabled={isLoading || !password}
            className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            {isLoading ? 'Signing in…' : 'Sign in'}
          </button>
        </form>
      </div>
    </div>
  )
}
