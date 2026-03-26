/**
 * Banner shown when the agent hits max_turns on a continuation-eligible tier.
 *
 * Instead of auto-synthesizing (which takes 2+ minutes and may repeat on
 * continuation), the user chooses: synthesize now with collected evidence,
 * or continue researching for more.
 */
interface MaxTurnsChoiceBannerProps {
  turnsUsed: number
  onSynthesize: () => void
  onContinue: () => void
}

export default function MaxTurnsChoiceBanner({
  turnsUsed,
  onSynthesize,
  onContinue,
}: MaxTurnsChoiceBannerProps) {
  return (
    <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
      <div className="mb-2 flex items-center gap-2 font-medium">
        <svg className="h-4 w-4 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"
          />
        </svg>
        Research paused &mdash; {turnsUsed} steps used
      </div>

      <p className="mb-3 text-xs text-amber-700">
        The agent used all available research steps. You can generate an answer from the evidence collected so far, or continue researching for more detail.
        <br />
        <strong>Refreshing the page will lose research progress.</strong>
      </p>

      <div className="flex items-center gap-2">
        <button
          onClick={onSynthesize}
          className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700 transition-colors"
        >
          Synthesize Now
        </button>
        <button
          onClick={onContinue}
          className="rounded-md border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium text-amber-700 hover:bg-amber-50 transition-colors"
        >
          Continue Researching
        </button>
      </div>
    </div>
  )
}
