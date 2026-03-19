/**
 * Research Guide modal — teaches lawyers how to write effective queries.
 *
 * Opened from the sidebar header (book icon). Renders as a centered modal
 * overlay at z-60 (above mobile drawer z-50, below tutorial z-70).
 */
import { useEffect } from 'react'

interface ResearchGuideProps {
  onClose: () => void
}

/* ── Before / After example card ─────────────────────────────────────────── */

function ExamplePair({ before, after }: { before: string; after: string }) {
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      <div className="rounded-lg border border-red-200/60 bg-red-50/40 px-3 py-2.5">
        <p className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-red-400">Before</p>
        <p className="text-xs leading-relaxed text-slate-600 italic">{before}</p>
      </div>
      <div className="rounded-lg border border-emerald-200/60 bg-emerald-50/40 px-3 py-2.5">
        <p className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-emerald-500">After</p>
        <p className="text-xs leading-relaxed text-slate-700">{after}</p>
      </div>
    </div>
  )
}

/* ── Tip section ─────────────────────────────────────────────────────────── */

function TipSection({
  number,
  title,
  description,
  example,
}: {
  number: number
  title: string
  description: string
  example?: { before: string; after: string }
}) {
  return (
    <div className="space-y-2">
      <div className="flex items-start gap-2.5">
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[#6B7A2A]/10 text-[10px] font-bold text-[#6B7A2A]">
          {number}
        </span>
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-slate-800">{title}</h3>
          <p className="mt-0.5 text-xs leading-relaxed text-slate-500">{description}</p>
        </div>
      </div>
      {example && <div className="ml-7.5"><ExamplePair {...example} /></div>}
    </div>
  )
}

/* ── Main modal ──────────────────────────────────────────────────────────── */

export function ResearchGuide({ onClose }: ResearchGuideProps) {
  // Close on Escape
  useEffect(() => {
    function handleKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose])

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/40" onClick={onClose} />

      {/* Card */}
      <div className="relative z-10 flex max-h-[85vh] w-full max-w-2xl flex-col rounded-2xl bg-white shadow-xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#6B7A2A]/10">
              <svg className="h-4.5 w-4.5 text-[#6B7A2A]" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.5}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 6.253v13m0-13C10.832 5.477 9.246 5 7.5 5S4.168 5.477 3 6.253v13C4.168 18.477 5.754 18 7.5 18s3.332.477 4.5 1.253m0-13C13.168 5.477 14.754 5 16.5 5c1.746 0 3.332.477 4.5 1.253v13C19.832 18.477 18.246 18 16.5 18c-1.746 0-3.332.477-4.5 1.253" />
              </svg>
            </div>
            <div>
              <h2 className="text-base font-semibold text-slate-800">Research Guide</h2>
              <p className="text-xs text-slate-400">Get better answers from your documents</p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="flex h-7 w-7 items-center justify-center rounded-full text-slate-400 hover:bg-slate-100 hover:text-slate-600 transition-colors"
            aria-label="Close"
          >
            <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>

        {/* Scrollable content */}
        <div className="overflow-y-auto px-6 py-5 space-y-6">

          {/* Intro */}
          <div className="rounded-xl border border-[#6B7A2A]/10 bg-[#6B7A2A]/[0.03] px-4 py-3">
            <p className="text-xs leading-relaxed text-slate-600">
              SIP Squirrel works best when you tell it <strong>what you're investigating</strong> and{' '}
              <strong>what you need</strong>. Think of it like briefing a research assistant — the more
              context you provide, the more targeted the results.
            </p>
          </div>

          {/* Tips */}
          <div className="space-y-5">
            <TipSection
              number={1}
              title="Give context about what you're investigating"
              description="Tell the tool what issue you're looking into. This helps it connect the dots across the documents and surface the most relevant content."
              example={{
                before: "What does the SIP say about volcanic emissions?",
                after: "EPA has proposed to partially disapprove Hawaii's Regional Haze SIP over how Hawaii adjusted baseline conditions to screen out volcanic sulfate. What in the SIP addresses this adjustment, and what data supports or undermines EPA's position?",
              }}
            />

            <TipSection
              number={2}
              title="Name specific facilities, programs, and documents"
              description="Environmental documents reference many facilities and analyses. Being specific avoids getting a general overview when you need particular details."
              example={{
                before: "What are the BART requirements?",
                after: "What BART determination did the state make for the Navajo Generating Station, including the emission limits and control technology selected for each pollutant?",
              }}
            />

            <TipSection
              number={3}
              title="Ask for both sides"
              description="If you're analyzing a contested issue, ask the tool to surface evidence on both sides. It will pull supporting and contrary content from the documents, so you have the full picture before forming your argument."
              example={{
                before: "Does the four-factor analysis support SCR?",
                after: "What evidence in the four-factor analysis supports selecting SCR for Unit 4, and what evidence cuts against it? Include the cost-effectiveness figures.",
              }}
            />

            <TipSection
              number={4}
              title="Ask for structured output when you need details"
              description="For analyses with multiple components, ask the tool to organize its response. This works well for four-factor analyses, BART determinations, and multi-facility comparisons."
              example={{
                before: "Summarize the four-factor analysis for Cholla.",
                after: "List each factor in the four-factor analysis for Cholla Unit 4, organized by pollutant. Include the specific cost-effectiveness values and the state's conclusion for each control option.",
              }}
            />

            <div className="space-y-2">
              <div className="flex items-start gap-2.5">
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[#6B7A2A]/10 text-[10px] font-bold text-[#6B7A2A]">
                  5
                </span>
                <div className="min-w-0">
                  <h3 className="text-sm font-semibold text-slate-800">Use follow-up questions to dig deeper</h3>
                  <p className="mt-0.5 text-xs leading-relaxed text-slate-500">
                    Don't stop at the first answer. Ask follow-up questions to narrow in on what matters — on
                    Focused, Analytical, and Deep tiers the tool keeps the conversation context, so each question
                    builds on the last. Suggested follow-ups also
                    appear below each answer pointing to related content in the documents. Use them as a starting
                    point, but your own follow-ups will often be more targeted.
                  </p>
                </div>
              </div>
              <div className="ml-7.5 space-y-3">
                <div className="space-y-1.5">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Digging deeper</p>
                  {[
                    "What page has the actual cost-effectiveness numbers for that SCR analysis?",
                    "Did any commenters challenge that conclusion in the response to comments?",
                    "Compare that to what the state proposed for the other units at the same facility.",
                    "Pull the specific emission limits from Table 4 — I need the exact numbers.",
                    "What does EPA say about this in the proposal?",
                    "Now do the same analysis for SO2.",
                  ].map((text, i) => (
                    <div key={i} className="rounded-lg border border-slate-200/60 bg-slate-50/50 px-3 py-2">
                      <p className="text-xs text-slate-600 italic">{text}</p>
                    </div>
                  ))}
                </div>
                <div className="space-y-1.5">
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Redirecting when the answer isn't what you needed</p>
                  {[
                    "That's too general — focus specifically on the NOx limits for Unit 3.",
                    "I'm not asking about the state's analysis. What did EPA say in its proposal about this issue?",
                    "Skip the background — just give me the numbers from the emissions inventory table.",
                    "That covered the wrong facility. I need the analysis for the Springerville plant, not Cholla.",
                  ].map((text, i) => (
                    <div key={i} className="rounded-lg border border-amber-200/60 bg-amber-50/30 px-3 py-2">
                      <p className="text-xs text-slate-600 italic">{text}</p>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            <div className="space-y-2">
              <div className="flex items-start gap-2.5">
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[#6B7A2A]/10 text-[10px] font-bold text-[#6B7A2A]">
                  6
                </span>
                <div className="min-w-0">
                  <h3 className="text-sm font-semibold text-slate-800">Choose the right research depth</h3>
                  <p className="mt-0.5 text-xs leading-relaxed text-slate-500">
                    Use the tier selector next to the query bar to control how thoroughly the tool researches
                    your question. Focused (default) is a great starting point — as you use the tool you'll
                    develop a sense for when a question needs deeper analysis or when a quick lookup will do.
                  </p>
                </div>
              </div>
              <div className="ml-7.5 space-y-1.5">
                <div className="rounded-lg border border-slate-200/60 bg-slate-50/50 px-3 py-2">
                  <p className="text-xs text-slate-700"><span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded bg-orange-100 text-[10px] text-orange-800 ring-1 ring-orange-300 mr-1.5 align-text-bottom">↯</span><strong>Quick</strong> — A single pass through the documents. Good for straightforward factual lookups like "What emission limit was set for Unit 4?" <span className="text-slate-400">(conversation follow-ups not available)</span></p>
                </div>
                <div className="rounded-lg border border-slate-200/60 bg-slate-50/50 px-3 py-2">
                  <p className="text-xs text-slate-700"><span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded bg-cyan-100 text-[10px] text-cyan-800 ring-1 ring-cyan-300 mr-1.5 align-text-bottom">◉</span><strong>Focused</strong> (default) — Multiple research passes with a lighter model. Balances thoroughness and speed for most everyday questions.</p>
                </div>
                <div className="rounded-lg border border-slate-200/60 bg-slate-50/50 px-3 py-2">
                  <p className="text-xs text-slate-700"><span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded bg-indigo-100 text-[10px] text-indigo-800 ring-1 ring-indigo-300 mr-1.5 align-text-bottom"><span className="inline-block -scale-x-100">∿</span></span><strong>Analytical</strong> — More research passes with a stronger model. Use when your question spans multiple sections or documents and you need a comprehensive answer.</p>
                </div>
                <div className="rounded-lg border border-slate-200/60 bg-slate-50/50 px-3 py-2">
                  <p className="text-xs text-slate-700"><span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded bg-fuchsia-100 text-[10px] text-fuchsia-800 ring-1 ring-fuchsia-300 mr-1.5 align-text-bottom">✦</span><strong>Deep</strong> — The most research passes, leaving no stone unturned. Best for complex cross-document analysis where you need every relevant detail surfaced.</p>
                </div>
                <p className="text-[11px] leading-relaxed text-slate-400 mt-1">
                  <svg className="inline-block h-3 w-3 mr-0.5 -mt-0.5 text-emerald-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}><path strokeLinecap="round" strokeLinejoin="round" d="M5 3v4M3 5h4M6 17v4m-2-2h4m5-16l2.286 6.857L21 12l-5.714 2.143L13 21l-2.286-6.857L5 12l5.714-2.143L13 3z"/></svg>
                  Higher tiers use more compute, which means higher cost and energy usage. Using Quick or Focused
                  when they'll get the job done is both budget-friendly and better for the environment.
                </p>
              </div>
            </div>
          </div>

          {/* Key principle callout */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3">
            <p className="text-xs leading-relaxed text-slate-600">
              <strong className="text-slate-700">Remember:</strong> You don't need to be an expert
              in prompt engineering. Just describe what you're researching the way you'd brief a
              colleague — what's the issue, what documents are involved, and what do you need to know.
              The more context you give, the better the results.
            </p>
          </div>

        </div>

        {/* Footer */}
        <div className="border-t border-slate-100 px-6 py-3">
          <button
            onClick={onClose}
            className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] transition-colors"
          >
            Got it
          </button>
        </div>
      </div>
    </div>
  )
}
