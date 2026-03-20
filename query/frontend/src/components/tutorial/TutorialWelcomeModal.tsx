/**
 * TutorialWelcomeModal — shown on first login when tutorial_completed is unset.
 * Offers "Start Tutorial" or "Skip for now".
 */
import { useTutorial } from '@/context/TutorialContext'

export function TutorialWelcomeModal() {
  const { start, dismissWelcomeModal } = useTutorial()

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/50">
      <div className="mx-4 w-full max-w-md rounded-2xl bg-white p-8 shadow-2xl">
        <div className="mb-6 text-center">
          <img src="/logo.png" alt="SIP Squirrel" className="mx-auto mb-4 h-24 w-24 object-contain" />
          <h2 className="text-2xl font-bold text-slate-800">Welcome to <span className="text-[#2B6B2B]">SIP</span> <span className="text-[#78621C]">Squirrel</span></h2>
          <p className="mt-3 text-sm text-slate-500 leading-relaxed">
            SIP Squirrel is an AI-powered research tool for complex environmental
            documents and regulatory filings. Ask any question and get precise
            answers backed by exact page numbers and quoted source text —
            fully traceable, so you can verify every response in seconds.
          </p>
          <p className="mt-2 text-sm text-slate-500">
            Would you like a quick walkthrough?
          </p>
        </div>
        <div className="flex flex-col gap-3">
          <button
            onClick={start}
            className="w-full rounded-xl bg-[#6B7A2A] px-6 py-3 text-sm font-semibold text-white transition-colors hover:bg-[#5a6622]"
          >
            Start Tutorial
          </button>
          <button
            onClick={dismissWelcomeModal}
            className="w-full rounded-xl border border-slate-200 px-6 py-3 text-sm font-medium text-slate-600 transition-colors hover:bg-slate-50"
          >
            Skip for now
          </button>
        </div>
      </div>
    </div>
  )
}
