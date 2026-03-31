/**
 * Canopy Hub marketing landing page.
 *
 * Brand palette:
 *   Forest green  #2B6B2B  — primary actions, headings accent
 *   Gold          #C9A227  — highlights, step numbers, badges
 *   Dark green    #1a2e1a  — main heading text
 *   Bg tint       #f4f8f4  — page background (light green wash)
 */
import type { Route } from '@/hooks/useHashRoute'

interface LandingPageProps {
  navigate: (to: Route) => void
}

export function LandingPage({ navigate }: LandingPageProps) {
  return (
    <div className="min-h-screen bg-[#f4f8f4] overflow-x-hidden font-sans">
      <NavBar navigate={navigate} />
      <HeroSection navigate={navigate} />
      <NothingMissedSection />
      <SipSquirrelIntroSection />
      <ComparisonSection />
      <HowItWorksSection />
      <FeaturesSection />
      <CtaBanner navigate={navigate} />
      <Footer />
    </div>
  )
}

// ─── Nav ──────────────────────────────────────────────────────────────────────

function NavBar({ navigate }: { navigate: (to: Route) => void }) {
  return (
    <nav className="sticky top-0 z-50 border-b border-[#2B6B2B]/10 bg-white/90 backdrop-blur-md">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-2 sm:px-4 py-3.5">
        <div className="flex items-center gap-1">
          <img src="/logo.png" alt="CanopyHub.ai" className="h-12 w-12 sm:h-16 sm:w-16 object-contain" />
          <span className="font-cormorant text-xl sm:text-2xl font-light tracking-tight">
            <span className="text-[#2B6B2B]">Canopy</span>
            <span className="text-[#1a2e1a]">Hub</span>
            <span className="text-[#C9A227]">.ai</span>
          </span>
        </div>
        <button
          type="button"
          onClick={() => navigate('/login')}
          className="rounded-lg px-4 py-2 text-sm font-medium text-slate-600 hover:text-[#1a2e1a] hover:bg-[#2B6B2B]/8 transition-all"
        >
          Sign In
        </button>
      </div>
    </nav>
  )
}

// ─── Hero ─────────────────────────────────────────────────────────────────────

function HeroSection({ navigate }: { navigate: (to: Route) => void }) {
  return (
    <section className="relative overflow-hidden">
      {/* Background: white gradient over the green page tint */}
      <div className="absolute inset-0 bg-gradient-to-b from-white via-white to-[#f4f8f4]" />
      {/* Decorative glows */}
      <div className="absolute -top-48 -right-48 h-[700px] w-[700px] rounded-full bg-[#2B6B2B]/6 blur-3xl pointer-events-none" />
      <div className="absolute top-0 -left-32 h-[400px] w-[400px] rounded-full bg-[#C9A227]/8 blur-3xl pointer-events-none" />

      <div className="relative mx-auto max-w-6xl px-4 sm:px-6 py-16 sm:py-24 lg:py-28">
        <div className="flex flex-col lg:flex-row items-center gap-12 lg:gap-16">

          {/* Copy */}
          <div className="flex-1 text-center lg:text-left">
            {/* Badge */}
            <div className="inline-flex items-center gap-2 rounded-full border border-[#C9A227]/40 bg-[#C9A227]/10 px-3.5 py-1 mb-7">
              <span className="h-1.5 w-1.5 rounded-full bg-[#C9A227]" />
              <span className="text-xs font-semibold text-[#9a7a1a] tracking-wide uppercase">
                Built for environmental lawyers
              </span>
            </div>

            <h1 className="font-lora text-4xl sm:text-5xl lg:text-[2.5rem] font-bold leading-[1.1] tracking-tight text-[#1a2e1a]">
              Research regulatory<br />
              documents{' '}
              <span className="italic text-[#2B6B2B] whitespace-nowrap">in minutes,</span><br />
              not days.
            </h1>

            <p className="mt-5 sm:mt-6 text-base sm:text-lg text-slate-600 leading-relaxed max-w-xl lg:mx-0 mx-auto">
              Built specifically for regulatory work, with deep domain knowledge at its core. Ask complex questions, dig deeper with follow-ups, and click any citation to jump straight to the highlighted passage — every answer grounded in your actual documents and ready to verify. Unlike general-purpose AI, SIP Squirrel searches your entire document library at once — no page limits, no one-file-at-a-time constraints.
            </p>

            <div className="mt-8 flex items-center justify-center lg:justify-start">
              <button
                type="button"
                onClick={() => navigate('/signup')}
                className="w-full sm:w-auto rounded-lg bg-[#2B6B2B] px-8 py-4 text-base font-semibold text-white shadow-sm hover:bg-[#245924] transition-colors"
              >
                Create an account and get started
              </button>
            </div>
          </div>

          {/* Mock query UI */}
          <div className="flex-1 w-full max-w-lg lg:max-w-none">
            <MockQueryUI />
          </div>

        </div>
      </div>
    </section>
  )
}

function MockQueryUI() {
  return (
    <div className="rounded-2xl border border-slate-200 bg-white shadow-2xl shadow-[#2B6B2B]/10 overflow-hidden">
      {/* Window chrome */}
      <div className="flex items-center gap-1.5 border-b border-slate-100 px-4 py-2.5 bg-slate-50/80">
        <span className="h-2.5 w-2.5 rounded-full bg-red-300" />
        <span className="h-2.5 w-2.5 rounded-full bg-amber-300" />
        <span className="h-2.5 w-2.5 rounded-full bg-green-300" />
        <div className="ml-2.5 min-w-0">
          <p className="truncate text-xs font-medium text-slate-700">Pecos River Compressor Station Controls</p>
          <p className="truncate text-[10px] text-slate-400">NM Regional Haze SIP</p>
        </div>
      </div>

      {/* Two-panel body: chat | pdf viewer */}
      <div className="flex min-h-0">

        {/* ── Left: conversation ── */}
        <div className="flex-1 min-w-0 flex flex-col border-r border-slate-100">

          <div className="flex-1 overflow-hidden px-3 py-3 space-y-3">
            {/* Q1 */}
            <div className="flex items-start gap-2">
              <Avatar initials="JD" color="slate" />
              <div className="rounded-xl rounded-tl-sm bg-slate-100 px-2.5 py-2 text-xs text-slate-700 leading-relaxed">
                What controls did New Mexico require for the Pecos River Compressor Station?
              </div>
            </div>

            {/* A1 — inline citations within the text */}
            <div className="flex items-start gap-2">
              <Avatar initials="SS" color="green" />
              <div className="flex-1 text-xs text-slate-700 leading-relaxed space-y-1.5">
                <p>
                  New Mexico required the Pecos River Compressor Station to install{' '}
                  <strong className="font-semibold text-slate-900">selective catalytic reduction (SCR)</strong>{' '}
                  on engines A-02 and A-03 for NO<sub>x</sub> reduction.{' '}
                  <InlineCite page="114" doc="NM Regional Haze SIP" />
                </p>
                <p>
                  New Mexico found SCR to be cost effective at{' '}
                  <strong className="font-semibold text-slate-900">$8,000/ton</strong> and{' '}
                  <strong className="font-semibold text-slate-900">$9,000/ton</strong>{' '}
                  for engines A-02 and A-03, respectively.{' '}
                  <InlineCite page="114" doc="NM Regional Haze SIP" />
                </p>
              </div>
            </div>

            {/* Q2 */}
            <div className="flex items-start gap-2">
              <Avatar initials="JD" color="slate" />
              <div className="rounded-xl rounded-tl-sm bg-slate-100 px-2.5 py-2 text-xs text-slate-700 leading-relaxed">
                Did New Mexico consider other control measures for the Pecos River Compressor Station?
              </div>
            </div>

            {/* A2 — fading out */}
            <div className="flex items-start gap-2">
              <Avatar initials="SS" color="green" />
              <div className="relative flex-1 text-xs text-slate-700 leading-relaxed overflow-hidden max-h-12">
                <p>
                  Yes, New Mexico also considered <strong className="font-semibold text-slate-900">replacement</strong> and{' '}
                  <strong className="font-semibold text-slate-900">electrification</strong> for the Pecos River engines but determined
                  those controls were not cost-effective.{' '}
                  <InlineCite page="41" doc="SIP Narrative" />
                </p>
                <div className="absolute inset-x-0 bottom-0 h-6 bg-gradient-to-t from-white to-transparent" />
              </div>
            </div>
          </div>

          {/* Query bar — matches the real UI */}
          <div className="border-t border-slate-100 px-3 py-2 bg-white">
            <div className="flex items-center gap-1 mb-1.5 flex-wrap">
              <span className="inline-flex items-center gap-1 rounded-md border border-[#6B7A2A]/30 bg-[#6B7A2A]/8 px-1.5 py-0.5 text-[9px] font-medium text-[#6B7A2A]">
                NM Regional Haze SIP
                <svg className="h-2 w-2 text-[#6B7A2A]/60" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                </svg>
              </span>
              <span className="text-[9px] text-slate-300 mx-0.5">·</span>
              {['Quick', 'Focused', 'Analytical'].map((tier) => (
                <span
                  key={tier}
                  className={`rounded px-1.5 py-0.5 text-[9px] font-medium ${
                    tier === 'Focused'
                      ? 'bg-[#6B7A2A] text-white'
                      : 'text-slate-400'
                  }`}
                >
                  {tier === 'Focused' ? '● ' : ''}{tier}
                </span>
              ))}
            </div>
            <div className="rounded-lg bg-slate-100 px-2.5 py-1.5 text-[10px] text-slate-400">
              Ask a question… type @ to mention a document
            </div>
          </div>
        </div>

        {/* ── Right: PDF viewer ── */}
        <div className="w-44 flex-shrink-0 flex flex-col bg-gray-50">
          {/* Viewer header */}
          <div className="border-b border-slate-200 px-2.5 py-2 flex items-center gap-1">
            <span className="text-[8px] font-medium text-slate-500 truncate">NM Regional Haze SIP</span>
            <span className="ml-auto text-[9px] font-semibold text-slate-500 flex-shrink-0">p. 114 / 3287</span>
          </div>

          {/* Simulated PDF page */}
          <div className="flex-1 bg-white mx-2 my-2 rounded border border-slate-200 px-2.5 py-3 flex flex-col gap-1.5 overflow-hidden shadow-sm">
            <TextLine width="w-full" dark />
            <TextLine width="w-10/12" />
            <TextLine width="w-full" />
            <TextLine width="w-9/12" />
            <TextLine width="w-full" />

            {/* Highlighted passage */}
            <div className="bg-yellow-200/80 px-1 py-1 -mx-1 flex flex-col gap-1">
              <TextLine width="w-full" highlight />
              <TextLine width="w-11/12" highlight />
              <TextLine width="w-full" highlight />
              <TextLine width="w-10/12" highlight />
              <TextLine width="w-8/12" highlight />
            </div>

            <TextLine width="w-full" />
            <TextLine width="w-9/12" />
            <TextLine width="w-full" />
            <TextLine width="w-7/12" />
            <TextLine width="w-full" />
            <TextLine width="w-10/12" />
            <TextLine width="w-full" />
            <TextLine width="w-8/12" />
            <TextLine width="w-full" />
            <TextLine width="w-11/12" />
            <TextLine width="w-full" />
            <TextLine width="w-9/12" />

            {/* Mock table */}
            <div className="mt-1 border border-slate-300 rounded-sm overflow-hidden text-[7px]">
              <div className="grid grid-cols-3 bg-slate-100 border-b border-slate-300">
                <div className="px-1 py-0.5 font-semibold text-slate-600 border-r border-slate-300">Engine</div>
                <div className="px-1 py-0.5 font-semibold text-slate-600 border-r border-slate-300">Control</div>
                <div className="px-1 py-0.5 font-semibold text-slate-600">$/ton</div>
              </div>
              {[
                { engine: 'A-02', control: 'SCR', cost: '$8,000', highlight: true },
                { engine: 'A-03', control: 'SCR', cost: '$9,000', highlight: true },
                { engine: 'A-02', control: 'Repl.', cost: '$23,000', highlight: false },
              ].map((row) => (
                <div key={row.engine + row.control} className="grid grid-cols-3 border-b border-slate-200 last:border-0">
                  <div className="px-1 py-0.5 text-slate-600 border-r border-slate-200">{row.engine}</div>
                  <div className="px-1 py-0.5 text-slate-600 border-r border-slate-200">{row.control}</div>
                  <div className="px-1 py-0.5 text-slate-600">{row.cost}</div>
                </div>
              ))}
            </div>

            <div className="sm:hidden flex flex-col gap-1.5">
              <TextLine width="w-full" />
              <TextLine width="w-10/12" />
              <TextLine width="w-full" />
              <TextLine width="w-8/12" />
              <TextLine width="w-full" />
              <TextLine width="w-11/12" />
              <TextLine width="w-full" />
              <TextLine width="w-9/12" />
              <TextLine width="w-full" />
              <TextLine width="w-7/12" />
              <TextLine width="w-full" />
              <TextLine width="w-10/12" />
            </div>

            <div className="flex-1" />
            <div className="text-center">
              <span className="text-[8px] text-slate-300">Page 114</span>
            </div>
          </div>
        </div>

      </div>
    </div>
  )
}

/** Inline citation chip — amber pill matching the real SIP Squirrel UI */
function InlineCite({ page, doc }: { page: string; doc: string }) {
  return (
    <span className="inline-flex items-center gap-0.5 mx-0.5 rounded px-1.5 py-0.5 bg-amber-100 border border-amber-200 text-amber-800 text-[9px] font-medium align-middle leading-none whitespace-nowrap">
      <svg className="h-2.5 w-2.5 flex-shrink-0 text-amber-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
      </svg>
      p.&nbsp;{page}&nbsp;·&nbsp;{doc}
    </span>
  )
}

function TextLine({ width, dark, highlight }: { width: string; dark?: boolean; highlight?: boolean }) {
  const color = highlight ? 'bg-amber-400/50' : dark ? 'bg-slate-400' : 'bg-slate-200'
  return <div className={`h-1.5 ${width} rounded-sm ${color}`} />
}

function Avatar({ initials, color }: { initials: string; color: 'slate' | 'green' }) {
  const base = 'mt-0.5 flex-shrink-0 h-6 w-6 rounded-full flex items-center justify-center text-[9px] font-bold'
  const palette = color === 'green'
    ? 'bg-[#6B7A2A]/15 text-[#6B7A2A]'
    : 'bg-slate-200 text-slate-500'
  return <div className={`${base} ${palette}`}>{initials}</div>
}


// ─── Nothing Missed ───────────────────────────────────────────────────────────

function NothingMissedSection() {
  return (
    <section className="bg-white border-b border-[#2B6B2B]/10">
      <div className="mx-auto max-w-6xl px-4 sm:px-6 py-16 sm:py-20">
        <div className="text-center mb-12">
          <h2 className="font-lora text-2xl sm:text-3xl font-bold text-[#1a2e1a]">
            Every element, fully searchable
          </h2>
          <p className="mt-3 text-slate-500 max-w-2xl mx-auto">
            Regulatory documents are dense with figures, multi-column tables, and footnotes.{' '}
            Our vision pipeline extracts and indexes them all — nothing gets lost.
          </p>
        </div>

        <div className="grid gap-6 md:grid-cols-3">
          <MockFigureCard />
          <MockTableCard />
          <MockFootnotesCard />
        </div>
      </div>
    </section>
  )
}

/** Mock bar chart — represents an emission control cost comparison figure */
function MockFigureCard() {
  const bars = [
    { label: 'SCR', height: 'h-10', color: 'bg-[#2B6B2B]' },
    { label: 'SNCR', height: 'h-16', color: 'bg-[#2B6B2B]/50' },
    { label: 'LNB', height: 'h-7', color: 'bg-[#2B6B2B]/40' },
    { label: 'ESP', height: 'h-20', color: 'bg-[#2B6B2B]/30' },
    { label: 'FGR', height: 'h-12', color: 'bg-[#2B6B2B]/45' },
  ]
  return (
    <div className="rounded-xl border border-slate-200 overflow-hidden shadow-sm flex flex-col">
      {/* Document excerpt header */}
      <div className="border-b border-slate-100 bg-slate-50 px-3 py-2 flex items-center gap-2">
        <svg className="h-3.5 w-3.5 text-slate-400 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z" />
        </svg>
        <span className="text-[10px] font-medium text-slate-500">Figure 4-2 · Cost Effectiveness Comparison</span>
      </div>

      {/* Chart */}
      <div className="bg-white px-4 pt-4 pb-3 flex-1">
        {/* Y-axis label */}
        <div className="text-[9px] text-slate-400 mb-2">Cost ($/ton NOₓ removed)</div>
        {/* Bars */}
        <div className="flex items-end gap-2 h-24 border-b border-l border-slate-200 px-1 pb-0">
          {bars.map((bar) => (
            <div key={bar.label} className="flex-1 flex flex-col items-center justify-end gap-1">
              <div className={`w-full rounded-t ${bar.height} ${bar.color} transition-all`} />
            </div>
          ))}
        </div>
        {/* X labels */}
        <div className="flex gap-2 px-1 mt-1">
          {bars.map((bar) => (
            <div key={bar.label} className="flex-1 text-center text-[9px] text-slate-400">{bar.label}</div>
          ))}
        </div>
      </div>

      <div className="border-t border-slate-100 bg-slate-50 px-3 py-2.5">
        <p className="text-sm font-semibold text-[#1a2e1a]">Figures & Charts</p>
        <p className="mt-0.5 text-xs text-slate-500">Charts and diagrams are extracted by a vision pipeline and made fully queryable.</p>
      </div>
    </div>
  )
}

/** Mock complex table — represents a multi-column BART analysis table */
function MockTableCard() {
  return (
    <div className="rounded-xl border border-slate-200 overflow-hidden shadow-sm flex flex-col">
      {/* Header */}
      <div className="border-b border-slate-100 bg-slate-50 px-3 py-2 flex items-center gap-2">
        <svg className="h-3.5 w-3.5 text-slate-400 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3 10h18M3 14h18M3 6h18M3 18h18" />
        </svg>
        <span className="text-[10px] font-medium text-slate-500">Table 5-1 · Four-Factor Analysis</span>
      </div>

      {/* Table */}
      <div className="bg-white p-3 overflow-hidden flex-1">
        <table className="w-full text-[9px] border-collapse">
          <thead>
            <tr className="bg-[#2B6B2B]/8">
              {/* Merged header spanning 2 cols */}
              <th className="border border-slate-200 px-1.5 py-1 text-left font-semibold text-slate-700" rowSpan={2}>
                Control Option
              </th>
              <th className="border border-slate-200 px-1.5 py-1 text-center font-semibold text-slate-700" colSpan={2}>
                Cost Analysis
              </th>
              <th className="border border-slate-200 px-1.5 py-1 text-center font-semibold text-slate-700" rowSpan={2}>
                Selected
              </th>
            </tr>
            <tr className="bg-[#2B6B2B]/5">
              <th className="border border-slate-200 px-1.5 py-1 text-center font-medium text-slate-600">$/ton</th>
              <th className="border border-slate-200 px-1.5 py-1 text-center font-medium text-slate-600">Rank</th>
            </tr>
          </thead>
          <tbody>
            {[
              { name: 'SCR', cost: '$3,200', rank: '1st', selected: true },
              { name: 'SNCR', cost: '$5,800', rank: '2nd', selected: false },
              { name: 'LNB/OFA', cost: '$1,100', rank: '—', selected: false },
            ].map((row) => (
              <tr key={row.name} className={row.selected ? 'bg-[#C9A227]/10' : ''}>
                <td className="border border-slate-200 px-1.5 py-1 text-slate-700 font-medium">{row.name}</td>
                <td className="border border-slate-200 px-1.5 py-1 text-center text-slate-600">{row.cost}</td>
                <td className="border border-slate-200 px-1.5 py-1 text-center text-slate-600">{row.rank}</td>
                <td className="border border-slate-200 px-1.5 py-1 text-center">
                  {row.selected && <span className="text-[#2B6B2B] font-bold">✓</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="border-t border-slate-100 bg-slate-50 px-3 py-2.5">
        <p className="text-sm font-semibold text-[#1a2e1a]">Complex Tables</p>
        <p className="mt-0.5 text-xs text-slate-500">Merged cells, multi-level headers, and wide tables are parsed and indexed accurately.</p>
      </div>
    </div>
  )
}

/** Mock footnotes card — represents in-text citations and footnote section */
function MockFootnotesCard() {
  return (
    <div className="rounded-xl border border-slate-200 overflow-hidden shadow-sm flex flex-col">
      {/* Header */}
      <div className="border-b border-slate-100 bg-slate-50 px-3 py-2 flex items-center gap-2">
        <svg className="h-3.5 w-3.5 text-slate-400 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
        </svg>
        <span className="text-[10px] font-medium text-slate-500">Section 4.3 · Cost Threshold</span>
      </div>

      {/* Document body with footnotes */}
      <div className="bg-white px-3.5 py-3 space-y-2 flex-1">
        <p className="text-[10px] text-slate-700 leading-relaxed">
          The state established a cost threshold of{' '}
          <strong className="font-semibold">$5,800/ton</strong>{' '}
          (in 2019 dollars) to determine cost-effectiveness for NOₓ controls.
          <sup className="text-[#2B6B2B] font-semibold ml-0.5">3</sup>{' '}
          This value was inflated from a $5,000/ton threshold
          <sup className="text-[#2B6B2B] font-semibold ml-0.5">4</sup>{' '}
          using the 2019 CEPCI ratio.
          <sup className="text-[#2B6B2B] font-semibold ml-0.5">5</sup>
        </p>

        {/* Divider + footnotes */}
        <div className="border-t border-slate-200 pt-2 space-y-1">
          {[
            { n: 3, text: 'EPA Regional Haze guidance, 2019 revision.' },
            { n: 4, text: 'State Implementation Plan § 4.2, Table 4-1.' },
            { n: 5, text: 'CEPCI data table, see p. 6 of this appendix.' },
          ].map((fn) => (
            <p key={fn.n} className="text-[9px] text-slate-500 leading-relaxed flex gap-1">
              <sup className="text-[#2B6B2B] font-semibold flex-shrink-0 mt-0.5">{fn.n}</sup>
              <span>{fn.text}</span>
            </p>
          ))}
        </div>
      </div>

      <div className="border-t border-slate-100 bg-slate-50 px-3 py-2.5">
        <p className="text-sm font-semibold text-[#1a2e1a]">Footnotes & References</p>
        <p className="mt-0.5 text-xs text-slate-500">Inline citation markers and table footnotes are preserved alongside their source text.</p>
      </div>
    </div>
  )
}

// ─── SIP Squirrel Intro ───────────────────────────────────────────────────────

function SipSquirrelIntroSection() {
  return (
    <section className="bg-[#f4f8f4] border-b border-[#2B6B2B]/10">
      <div className="mx-auto max-w-6xl px-4 sm:px-6 py-16 sm:py-20 text-center">
        <p className="text-base tracking-[0.3em] uppercase font-semibold text-[#9a7a1a] mb-4">Introducing</p>
        <div className="flex items-center justify-center gap-3 mb-5">
          <img src="/sipsquirrel-logo.png" alt="" className="h-20 w-20 object-contain" />
          <span className="font-cormorant text-4xl sm:text-5xl font-semibold">
            <span className="text-[#2B6B2B]">SIP</span>
            <span className="text-[#78621C]"> Squirrel</span>
          </span>
        </div>
        <p className="text-lg text-slate-600 max-w-xl mx-auto leading-relaxed">
          CanopyHub's first research tool — purpose-built for State Implementation Plans (SIPs) and the regulatory documents that surround them.
        </p>
      </div>
    </section>
  )
}

// ─── Comparison ───────────────────────────────────────────────────────────────

const COMPARISON_ROWS = [
  { label: 'Documents per query',  chatbot: 'One file at a time',        squirrel: 'Your entire library at once' },
  { label: 'Page limits',          chatbot: 'Hard cap on document size',  squirrel: 'No page limits' },
  { label: 'Domain knowledge',     chatbot: 'None — you explain the context', squirrel: 'Pre-loaded regulatory vocabulary' },
  { label: 'Citations',            chatbot: 'Approximate or hallucinated', squirrel: 'Exact page + quoted source text' },
  { label: 'Figures & tables',     chatbot: 'Often missed or misread',    squirrel: 'Vision pipeline reads every element' },
]

function ComparisonSection() {
  return (
    <section className="bg-white border-b border-[#2B6B2B]/10">
      <div className="mx-auto max-w-4xl px-4 sm:px-6 py-16 sm:py-20">
        <div className="text-center mb-10">
          <h2 className="font-lora text-2xl sm:text-3xl font-bold text-[#1a2e1a]">
            Why not just use a general AI tool?
          </h2>
          <p className="mt-3 text-slate-500 max-w-xl mx-auto">
            General-purpose AI is impressive — but it wasn't built for this work.
          </p>
        </div>

        <div className="overflow-hidden rounded-xl border border-[#2B6B2B]/15 shadow-sm">
          {/* Header row */}
          <div className="grid grid-cols-3 bg-[#1a2e1a] text-white text-sm font-semibold">
            <div className="px-5 py-3.5 text-white/50 text-xs uppercase tracking-wide" />
            <div className="px-5 py-3.5 border-l border-white/10">General AI</div>
            <div className="px-5 py-3.5 border-l border-white/10 text-[#C9A227]">SIP Squirrel</div>
          </div>

          {/* Data rows */}
          {COMPARISON_ROWS.map((row, i) => (
            <div
              key={row.label}
              className={`grid grid-cols-3 text-sm ${i % 2 === 0 ? 'bg-white' : 'bg-[#f4f8f4]'}`}
            >
              <div className="px-5 py-4 font-medium text-[#1a2e1a]">{row.label}</div>
              <div className="px-5 py-4 border-l border-[#2B6B2B]/10 text-slate-400 flex items-center gap-2">
                <span className="flex-shrink-0 text-slate-300">✗</span>
                {row.chatbot}
              </div>
              <div className="px-5 py-4 border-l border-[#2B6B2B]/10 text-[#2B6B2B] font-medium flex items-center gap-2">
                <span className="flex-shrink-0 text-[#2B6B2B]">✓</span>
                {row.squirrel}
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

// ─── How It Works ─────────────────────────────────────────────────────────────

function HowItWorksSection() {
  const steps = [
    {
      number: '01',
      title: 'A library of SIPs are organized and ready',
      description:
        'SIPs, EPA proposals, final rules, and response-to-comments — grouped by docket and indexed for instant search.',
    },
    {
      number: '02',
      title: 'Scope and query',
      description:
        'Scope your query to a single document, an entire document group, or a specific subset of documents. Ask complex, multi-part questions in plain English, then converse to dig deeper.',
    },
    {
      number: '03',
      title: 'Get a cited response',
      description:
        'Responses can span multiple documents and include many citations. Every citation links to a specific page and highlights the exact quoted passage in the document viewer.',
    },
  ]

  return (
    <section className="border-y border-[#2B6B2B]/10 bg-white">
      <div className="mx-auto max-w-6xl px-4 sm:px-6 py-16 sm:py-20">
        <div className="text-center mb-12 sm:mb-16">
          <h2 className="font-lora text-2xl sm:text-3xl font-bold text-[#1a2e1a]">How it works</h2>
          <p className="mt-3 text-slate-500 max-w-2xl mx-auto">
            SIP Squirrel is a research assistant that understands regulatory language — four-factor analyses, Reasonable Progress Goals, response-to-comments — and grounds every response in your actual documents, with citations you can verify. Not keyword search. Not a chatbot that guesses.
          </p>
        </div>
        <div className="grid gap-10 md:grid-cols-3 md:gap-12">
          {steps.map((step) => (
            <div key={step.number}>
              <div className="font-lora text-5xl sm:text-6xl font-bold text-[#C9A227]/30 leading-none mb-4 select-none">
                {step.number}
              </div>
              <h3 className="text-base font-semibold text-[#1a2e1a] mb-2">{step.title}</h3>
              <p className="text-sm text-slate-500 leading-relaxed">{step.description}</p>
            </div>
          ))}
        </div>
        <p className="mt-12 text-center text-xs text-slate-400 italic max-w-2xl mx-auto">
          Powered by hybrid semantic search, AI with deep environmental regulatory domain awareness, and a vision pipeline that reads every figure and table in your documents.
        </p>
      </div>
    </section>
  )
}

// ─── Features ─────────────────────────────────────────────────────────────────

const FEATURES = [
  {
    title: 'Domain-Aware Research',
    description:
      'Pre-loaded with deep knowledge of the relevant regulatory frameworks and terminology. Ask questions in the language you use every day — no need to explain the domain context.',
    icon: (
      <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 6l3 1m0 0l-3 9a5.002 5.002 0 006.001 0M6 7l3 9M6 7l6-2m6 2l3-1m-3 1l-3 9a5.002 5.002 0 006.001 0M18 7l3 9m-3-9l-6-2m0-2v2m0 16V5m0 16H9m3 0h3" />
      </svg>
    ),
  },
  {
    title: 'Entire Corpus, One Query',
    description:
      'Search across your entire library simultaneously — a full docket\'s worth of SIPs, proposals, and response-to-comments, all indexed and ready. No page limits, no one-file-at-a-time constraints. Each answer is attributed to its exact source document.',
    icon: (
      <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10" />
      </svg>
    ),
  },
  {
    title: 'Excel & Workbook Support',
    description:
      'Ingest analytical workbooks alongside PDFs. Sheet data is fully searchable within the same working group.',
    icon: (
      <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M3 10h18M3 14h18m-9-4v8m-7 0h14a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z" />
      </svg>
    ),
  },
  {
    title: 'Adjustable Research Depth',
    description:
      'Choose Quick for fast answers or Deep for exhaustive multi-document analysis. Four tiers let you balance thoroughness against time and cost.',
    icon: (
      <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 6V4m0 2a2 2 0 100 4m0-4a2 2 0 110 4m-6 8a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4m6 6v10m6-2a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4" />
      </svg>
    ),
  },
  {
    title: 'Multiple Research Threads',
    description:
      'Save and name your research conversations. Come back to them later, or run several in parallel — one for each facility, filing, or issue you\'re tracking.',
    icon: (
      <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
      </svg>
    ),
  },
  {
    title: 'Built for the Way You Work',
    description:
      'Follow-up suggestions keep research moving. Auto-generated summaries capture what you found. Export to PDF or Word for sharing. Voice input and full mobile support for research anywhere.',
    icon: (
      <svg className="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
      </svg>
    ),
  },
]

function FeaturesSection() {
  return (
    <section className="mx-auto max-w-6xl px-4 sm:px-6 py-16 sm:py-20">
      <div className="text-center mb-12">
        <h2 className="font-lora text-2xl sm:text-3xl font-bold text-[#1a2e1a]">
          Everything you need to digest a docket
        </h2>
        <p className="mt-3 text-slate-500 max-w-xl mx-auto">
          Designed around the way environmental lawyers actually work with regulatory documents.
        </p>
      </div>
      <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
        {FEATURES.map((feature) => (
          <div
            key={feature.title}
            className="group rounded-xl border border-[#2B6B2B]/12 bg-white p-6 shadow-sm hover:shadow-md hover:border-[#2B6B2B]/30 transition-all duration-200"
          >
            <div className="mb-4 flex items-center justify-between">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[#2B6B2B]/10 text-[#2B6B2B] group-hover:bg-[#2B6B2B]/15 transition-colors">
                {feature.icon}
              </div>
            </div>
            <h3 className="text-sm font-semibold text-[#1a2e1a]">{feature.title}</h3>
            <p className="mt-1.5 text-sm text-slate-500 leading-relaxed">{feature.description}</p>
          </div>
        ))}
      </div>
    </section>
  )
}

// ─── CTA Banner ───────────────────────────────────────────────────────────────

function CtaBanner({ navigate }: { navigate: (to: Route) => void }) {
  return (
    <section className="relative overflow-hidden bg-[#1a2e1a]">
      {/* Gold glow top-left, green glow bottom-right */}
      <div className="absolute -top-24 -left-24 h-72 w-72 rounded-full bg-[#C9A227]/15 blur-3xl pointer-events-none" />
      <div className="absolute -bottom-24 -right-24 h-72 w-72 rounded-full bg-[#2B6B2B]/40 blur-3xl pointer-events-none" />

      <div className="relative mx-auto max-w-4xl px-4 sm:px-6 py-16 sm:py-20 text-center">
        <img
          src="/logo-white.png"
          alt=""
          className="mx-auto mb-6 h-28 w-28 object-contain opacity-60"
        />
        <h2 className="font-lora text-2xl sm:text-3xl font-bold text-white">
          Start querying and get answers now.
        </h2>
        <p className="mt-4 text-base text-white/50 max-w-md mx-auto leading-relaxed">
          Create an account or sign in to begin.
        </p>
        <div className="mt-8 flex flex-col sm:flex-row items-center justify-center gap-3">
          <button
            type="button"
            onClick={() => navigate('/signup')}
            className="w-full sm:w-auto rounded-lg bg-[#2B6B2B] px-7 py-3 text-sm font-semibold text-white shadow-sm hover:bg-[#245924] transition-colors"
          >
            Create account
          </button>
          <button
            type="button"
            onClick={() => navigate('/login')}
            className="w-full sm:w-auto rounded-lg border border-white/15 px-7 py-3 text-sm font-semibold text-white/70 hover:bg-white/8 hover:text-white transition-all"
          >
            Sign in
          </button>
        </div>
      </div>
    </section>
  )
}

// ─── Footer ───────────────────────────────────────────────────────────────────

function Footer() {
  return (
    <footer className="border-t border-[#2B6B2B]/10 bg-white">
      <div className="mx-auto max-w-6xl px-2 sm:px-4 py-6 flex flex-col sm:flex-row items-center justify-between gap-3">
        <div className="flex items-center gap-1">
          <img src="/logo.png" alt="" className="h-10 w-10 object-contain" />
          <span className="font-cormorant text-base font-light tracking-tight">
            <span className="text-[#2B6B2B]">Canopy</span>
            <span className="text-[#1a2e1a]">Hub</span>
            <span className="text-[#C9A227]">.ai</span>
          </span>
        </div>
        <div className="flex items-center gap-4">
          <a
            href="mailto:info@canopyhub.ai"
            className="text-xs text-slate-400 hover:text-slate-600 transition-colors"
          >
            info@canopyhub.ai
          </a>
          <span className="text-slate-300">·</span>
          <p className="text-xs text-slate-400">
            &copy; {new Date().getFullYear()} CanopyHub.ai
          </p>
        </div>
      </div>
    </footer>
  )
}
