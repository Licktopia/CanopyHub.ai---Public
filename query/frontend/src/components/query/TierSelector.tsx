/**
 * Four-option toggle for selecting the agent quality/cost tier.
 *
 * Renders as a compact segmented control: Quick | Focused | Analytical | Deep.
 * Each tier has a subtle color accent and small icon to help it stand out.
 * An (i) button shows a popover with detailed tier descriptions.
 * Persisted in localStorage by the parent (QueryBar).
 */
import { Fragment, useState, useRef, useEffect, useCallback } from 'react'
import { createPortal } from 'react-dom'
import type { QualityTier } from '@/types/api'

interface TierSelectorProps {
  value: QualityTier
  onChange: (tier: QualityTier) => void
  disabled?: boolean
  /** Stretches the selector to fill its container (used in mobile stacked layout). */
  fullWidth?: boolean
}

const TIERS: {
  key: QualityTier
  label: string
  title: string
  description: string
  icon: string
  activeClasses: string
}[] = [
  {
    key: 'quick',
    label: 'Quick',
    title: 'Single-turn answer — fastest and cheapest',
    description: 'Fast single-turn answer - best for simple factual lookups at the lowest cost.',
    icon: '↯',
    activeClasses: 'bg-orange-100 text-orange-800 ring-1 ring-orange-300',
  },
  {
    key: 'focused',
    label: 'Focused',
    title: 'Brief multi-turn research — affordable follow-ups (default)',
    description: 'Efficient multi-turn research - good for focused questions and follow-ups.',
    icon: '◉',
    activeClasses: 'bg-cyan-100 text-cyan-800 ring-1 ring-cyan-300',
  },
  {
    key: 'analytical',
    label: 'Analytical',
    title: 'Thorough research — balanced cost and quality',
    description: 'Thorough research - recommended for more complex queries.',
    icon: '∿',
    activeClasses: 'bg-indigo-100 text-indigo-800 ring-1 ring-indigo-300',
  },
  {
    key: 'deep',
    label: 'Deep',
    title: 'Exhaustive research — highest cost',
    description: 'Exhaustive research — leaves no stone unturned. Highest cost.',
    icon: '✦',
    activeClasses: 'bg-fuchsia-100 text-fuchsia-800 ring-1 ring-fuchsia-300',
  },
]

function InfoPopover({ anchorRef, onClose }: { anchorRef: React.RefObject<HTMLButtonElement | null>; onClose: () => void }) {
  const popoverRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null)

  // Position above the anchor button
  useEffect(() => {
    if (!anchorRef.current) return
    const rect = anchorRef.current.getBoundingClientRect()
    setPos({
      top: rect.top - 8, // 8px gap above button
      left: rect.right,  // right-aligned with button
    })
  }, [anchorRef])

  // Close on outside click
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (
        popoverRef.current && !popoverRef.current.contains(e.target as Node) &&
        anchorRef.current && !anchorRef.current.contains(e.target as Node)
      ) {
        onClose()
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [anchorRef, onClose])

  if (!pos) return null

  return createPortal(
    <div
      ref={popoverRef}
      className="fixed z-[9999] w-72 -translate-y-full rounded-lg border border-slate-200 bg-white p-3 shadow-lg"
      style={{ top: pos.top, left: pos.left - 288 }}
    >
      <p className="mb-2 text-[11px] font-semibold text-slate-700">Research Modes</p>
      <div className="space-y-1.5">
        {TIERS.map(({ key, label, icon, description, activeClasses }) => (
          <div key={key} className="flex items-baseline gap-2">
            <span className={`flex h-4 w-4 shrink-0 items-center justify-center rounded text-[10px] ${activeClasses}`}>
              <span className={key === 'analytical' ? 'inline-block -scale-x-100' : ''}>{icon}</span>
            </span>
            <div>
              <span className="text-[11px] font-medium text-slate-700">{label}</span>
              <span className="text-[11px] text-slate-500"> — {description}</span>
            </div>
          </div>
        ))}
      </div>
    </div>,
    document.body,
  )
}

export function TierSelector({ value, onChange, disabled, fullWidth = false }: TierSelectorProps) {
  const [showInfo, setShowInfo] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const handleClose = useCallback(() => setShowInfo(false), [])

  return (
    <div className={`flex items-center gap-1 ${fullWidth ? 'w-full' : 'shrink-0'}`}>
      <div className={`flex gap-0.5 rounded-lg border border-slate-200 bg-slate-100/60 p-0.5 ${fullWidth ? 'flex-1' : ''}`}>
        {TIERS.map(({ key, label, title, icon, activeClasses }, index) => (
          <Fragment key={key}>
            {/* Divider after Quick — visually separates the single-turn mode from the multi-turn ones */}
            {index === 1 && <div className="mx-1 w-px self-stretch bg-slate-400/60" />}
            <button
              title={title}
              disabled={disabled}
              onClick={() => onChange(key)}
              className={`flex items-center justify-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition-all ${fullWidth ? 'flex-1' : ''} ${
                value === key
                  ? `${activeClasses} shadow-sm`
                  : 'text-slate-400 hover:bg-slate-50 hover:text-slate-500'
              } disabled:cursor-not-allowed disabled:opacity-50`}
            >
              <span className={`text-[10px]${key === 'analytical' ? ' inline-block -scale-x-100' : ''}`}>{icon}</span>
              {label}
            </button>
          </Fragment>
        ))}
      </div>
      <button
        ref={btnRef}
        type="button"
        onClick={() => setShowInfo(!showInfo)}
        className="flex h-4 w-4 items-center justify-center rounded-full border border-slate-300/70 text-[10px] font-semibold text-slate-500 hover:border-slate-400 hover:bg-slate-100 hover:text-slate-700"
        title="About research modes"
      >
        i
      </button>
      {showInfo && <InfoPopover anchorRef={btnRef} onClose={handleClose} />}
    </div>
  )
}
