/**
 * Marketing landing page — hero + feature highlights + CTAs.
 *
 * Minimal v1: clean, professional, matches SIP Squirrel brand palette.
 */
import type { Route } from '@/hooks/useHashRoute'

interface LandingPageProps {
  navigate: (to: Route) => void
}

export function LandingPage({ navigate }: LandingPageProps) {
  return (
    <div className="min-h-screen bg-[#faf8f4]">
      {/* Nav */}
      <nav className="border-b border-slate-200/60 bg-white/80 backdrop-blur-sm">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-4 sm:px-6 py-3 sm:py-4">
          <div className="flex items-center gap-2 sm:gap-3">
            <img src="/logo.png" alt="" className="h-10 w-10 sm:h-14 sm:w-14 object-contain" />
            <span className="font-lora text-lg sm:text-xl font-bold">
              <span className="text-[#6B7A2A]">Canopy</span>
              <span className="text-[#3D1C02]"> Hub</span>
            </span>
          </div>
          <div className="flex items-center gap-2 sm:gap-3">
            <button
              onClick={() => navigate('/login')}
              className="rounded-lg px-3 sm:px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 transition-colors"
            >
              Sign In
            </button>
            <button
              onClick={() => navigate('/signup')}
              className="rounded-lg bg-[#6B7A2A] px-3 sm:px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] transition-colors"
            >
              Create Account
            </button>
          </div>
        </div>
      </nav>

      {/* Hero */}
      <section className="mx-auto max-w-4xl px-6 py-12 sm:py-24 text-center">
        <img src="/logo.png" alt="Canopy Hub" className="mx-auto mb-6 sm:mb-10 h-28 w-28 sm:h-48 sm:w-48 object-contain" />
        <h1 className="font-lora text-3xl sm:text-5xl font-bold leading-tight text-[#3D1C02]">
          Research environmental law documents{' '}
          <span className="text-[#6B7A2A]">in plain English</span>
        </h1>
        <p className="mx-auto mt-4 sm:mt-6 max-w-2xl text-base sm:text-lg text-slate-600">
          Upload SIP documents, EPA actions, and regulatory filings. Ask questions in natural language.
          Get precise answers with exact page citations.
        </p>
        <div className="mt-8 sm:mt-10 flex flex-col sm:flex-row items-center justify-center gap-3 sm:gap-4">
          <button
            onClick={() => navigate('/signup')}
            className="w-full sm:w-auto rounded-lg bg-[#6B7A2A] px-6 py-3 text-base font-medium text-white shadow-sm hover:bg-[#5a6622] transition-colors"
          >
            Get Started
          </button>
          <button
            onClick={() => navigate('/login')}
            className="w-full sm:w-auto rounded-lg border border-slate-300 bg-white px-6 py-3 text-base font-medium text-slate-700 shadow-sm hover:bg-slate-50 transition-colors"
          >
            Sign In
          </button>
        </div>
      </section>

      {/* Feature cards */}
      <section className="mx-auto max-w-5xl px-6 pb-24">
        <div className="grid gap-8 md:grid-cols-3">
          <FeatureCard
            title="Plain-English Queries"
            description="Ask about facilities, emission controls, four-factor analyses, or any topic in your documents. No special syntax needed."
            icon={
              <svg className="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z" />
              </svg>
            }
          />
          <FeatureCard
            title="Exact Citations"
            description="Every answer includes page numbers and quoted source text. Click a citation to jump directly to the page in the document."
            icon={
              <svg className="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
            }
          />
          <FeatureCard
            title="Built for Environmental Law"
            description="Understands SIP terminology, BART determinations, four-factor analyses, Regional Haze requirements, and EPA action structures."
            icon={
              <svg className="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 6l3 1m0 0l-3 9a5.002 5.002 0 006.001 0M6 7l3 9M6 7l6-2m6 2l3-1m-3 1l-3 9a5.002 5.002 0 006.001 0M18 7l3 9m-3-9l-6-2m0-2v2m0 16V5m0 16H9m3 0h3" />
              </svg>
            }
          />
        </div>
      </section>

      {/* Footer */}
      <footer className="border-t border-slate-200/60 bg-white/50 py-6 text-center text-xs text-slate-400">
        Canopy Hub
      </footer>
    </div>
  )
}

function FeatureCard({ title, description, icon }: { title: string; description: string; icon: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg bg-[#6B7A2A]/10 text-[#6B7A2A]">
        {icon}
      </div>
      <h2 className="text-base font-semibold text-slate-800">{title}</h2>
      <p className="mt-2 text-sm text-slate-500">{description}</p>
    </div>
  )
}
