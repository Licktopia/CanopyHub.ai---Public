/**
 * Banner shown below a forced-synthesis answer when research gaps remain.
 *
 * Lets the user either continue researching (new agent request with
 * continuation context) or dismiss the banner (accept the partial answer).
 */
interface ContinuationBannerProps {
  researchGaps: string[]
  turnsUsed: number
  onContinue: () => void
  onDismiss: () => void
}

export default function ContinuationBanner({
  researchGaps,
  turnsUsed,
  onContinue,
  onDismiss,
}: ContinuationBannerProps) {
  return (
    <div className="mt-3 rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
      <div className="mb-2 flex items-center gap-2 font-medium">
        <svg className="h-4 w-4 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
          />
        </svg>
        Research paused &mdash; {turnsUsed} steps used
      </div>

      {researchGaps.length > 0 && (
        <div className="mb-3">
          <p className="mb-1 text-xs font-medium text-blue-700">Still needed:</p>
          <ul className="list-inside list-disc space-y-0.5 text-xs text-blue-700">
            {researchGaps.map((gap, i) => (
              <li key={i}>{gap}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex items-center gap-2">
        <button
          onClick={onContinue}
          className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 transition-colors"
        >
          Continue Researching
        </button>
        <button
          onClick={onDismiss}
          className="rounded-md border border-blue-300 bg-white px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-50 transition-colors"
        >
          This is sufficient
        </button>
      </div>
    </div>
  )
}
