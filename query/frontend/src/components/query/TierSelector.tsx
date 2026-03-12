/**
 * Three-option toggle for selecting the agent quality/cost tier.
 *
 * Renders as a compact segmented control: Deep | Focused | Quick.
 * Each tier has a subtle color accent and small icon to help it stand out.
 * Persisted in localStorage by the parent (QueryBar).
 */
import type { QualityTier } from '@/types/api'

interface TierSelectorProps {
  value: QualityTier
  onChange: (tier: QualityTier) => void
  disabled?: boolean
}

const TIERS: {
  key: QualityTier
  label: string
  title: string
  icon: string
  activeClasses: string
}[] = [
  {
    key: 'quick',
    label: 'Quick',
    title: 'Single-turn answer — fastest and cheapest',
    icon: '↯',
    activeClasses: 'bg-amber-50 text-amber-700 ring-1 ring-amber-200',
  },
  {
    key: 'focused',
    label: 'Focused',
    title: 'Targeted research — balanced cost and quality (default)',
    icon: '◉',
    activeClasses: 'bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200',
  },
  {
    key: 'deep',
    label: 'Deep',
    title: 'Exhaustive research — more tool calls, higher cost',
    icon: '◈',
    activeClasses: 'bg-violet-50 text-violet-700 ring-1 ring-violet-200',
  },
]

export function TierSelector({ value, onChange, disabled }: TierSelectorProps) {
  return (
    <div className="flex shrink-0 items-center">
      <div className="flex gap-0.5 rounded-lg border border-slate-200 bg-slate-100/60 p-0.5">
        {TIERS.map(({ key, label, title, icon, activeClasses }) => (
          <button
            key={key}
            title={title}
            disabled={disabled}
            onClick={() => onChange(key)}
            className={`flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition-all ${
              value === key
                ? `${activeClasses} shadow-sm`
                : 'text-slate-400 hover:bg-slate-50 hover:text-slate-500'
            } disabled:cursor-not-allowed disabled:opacity-50`}
          >
            <span className="text-[9px]">{icon}</span>
            {label}
          </button>
        ))}
      </div>
    </div>
  )
}
