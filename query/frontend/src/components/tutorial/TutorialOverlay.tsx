/**
 * TutorialOverlay — spotlight + tooltip for each tutorial step.
 *
 * Spotlight technique: a single SVG overlay that punches transparent holes for
 * each target element, so multiple spotlights can be shown cleanly without the
 * double-darkening that stacked box-shadows produce.
 *
 * Tooltip positioning priority (relative to the primary/first target):
 *   1. Right — when ≥340px available to the right (left-side elements).
 *   2. Below — default when there's space.
 *   3. Above — when near the bottom of the screen.
 *   4. Centred vertically — fallback when the target fills the full height.
 *
 * Gate steps (pointer-events: none on background) let the user interact with
 * the highlighted element directly. Non-gate steps block background interaction
 * until the user clicks the Next button.
 */
import { useEffect, useRef, useState, useCallback, type ReactNode } from 'react'
import { useTutorial, GATE_STEPS, type TutorialStep } from '@/context/TutorialContext'

interface DragStart { startX: number; startY: number; baseX: number; baseY: number }

interface StepConfig {
  /** One or more data-tutorial-id values to spotlight. */
  targetId: string | string[] | null
  title: string
  body: ReactNode
  nextLabel: string | null  // null = gate step
}

/** Replica of the inline excerpt badge rendered in answers. */
function ExampleTag({ type }: { type: 'text' | 'table' }) {
  const isTable = type === 'table'
  const colorCls = isTable
    ? 'bg-amber-50 text-amber-700 border-amber-200'
    : 'bg-blue-50 text-blue-700 border-blue-200'
  const label = isTable ? 'Table 1 · p. 42' : 'Excerpt 1 · p. 12'
  const icon = isTable ? (
    <svg className="mr-1 h-3 w-3 shrink-0" viewBox="0 0 16 16" fill="currentColor">
      <path d="M0 2a2 2 0 012-2h12a2 2 0 012 2v12a2 2 0 01-2 2H2a2 2 0 01-2-2V2zm2-1a1 1 0 00-1 1v3h4V1H2zm4 0v4h4V1H6zm5 0v4h3V2a1 1 0 00-1-1h-2zM1 6v3h4V6H1zm4 4H1v3a1 1 0 001 1h3v-4zm1 0v4h4v-4H6zm5 4h2a1 1 0 001-1v-3h-3v4zm3-5V6h-3v3h3zm-9 0V6H6v3H6z"/>
    </svg>
  ) : (
    <svg className="mr-1 h-3 w-3 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
    </svg>
  )
  return (
    <span className={`inline-flex items-center px-1.5 py-0.5 text-xs font-medium border rounded whitespace-nowrap align-middle mx-0.5 ${colorCls}`}>
      {icon}{label}
    </span>
  )
}

const STEPS: Record<NonNullable<TutorialStep>, StepConfig> = {
  1: {
    targetId: null,
    title: 'Welcome to SIP Squirrel',
    body: 'This tutorial walks you through querying a real Regional Haze SIP document and finding answers with exact citations. It only takes a few minutes.',
    nextLabel: "Let's go →",
  },
  2: {
    targetId: 'document-sidebar',
    title: 'Document Library',
    body: 'This is the document library. Before asking a question, you need to set your query scope.\n\nStart by selecting a Working Group from the picker at the top — this loads a related set of documents into the scope selector below.\n\nOnce a group is loaded, you can scope to the full group (broad questions) or check individual documents within it (targeted questions — faster and more accurate when you know which file has the answer).',
    nextLabel: 'Got it →',
  },
  3: {
    targetId: 'hawaii-bundle-header',
    title: 'Set your scope',
    body: 'Check the Hawaii Regional Haze SIP working group to scope your query to the full filing.\n\nYou can also expand the working group and check individual documents to narrow your query.',
    nextLabel: null,
  },
  4: {
    // Dynamically extended with 'send-button' once typing completes — see component.
    targetId: ['document-sidebar', 'query-input', 'send-button'],
    title: 'Ask a question',
    body: "I've entered a real query for you — the kind of complex question you might ask about a facility in this SIP. Press Enter or click the send button to run it.",
    nextLabel: null,
  },
  5: {
    targetId: null,
    title: 'Searching the document…',
    body: 'SIP Squirrel is searching the document and composing an answer with citations. This usually takes 1–2 minutes.',
    nextLabel: null,
  },
  6: {
    targetId: null,
    title: 'Citation tags',
    body: (
      <>
        <span>The answer includes inline citation tags linked to exact passages in the document. Text citations look like </span>
        <ExampleTag type="text" />
        <span> and table citations look like </span>
        <ExampleTag type="table" />
        <span>. Click on one of the tags in the answer to open the source passage.</span>
      </>
    ),
    nextLabel: null,
  },
  7: {
    targetId: null,
    title: 'PDF Viewer',
    body: 'The PDF viewer jumps directly to the cited page. You can scroll, navigate pages, and verify every claim against the source document.',
    nextLabel: 'Got it →',
  },
  8: {
    targetId: null,
    title: 'Follow-up questions',
    body: (
      <>
        <span>You can continue the conversation. Try:</span>
        <div className="mt-2 space-y-1.5">
          <p className="text-sm font-medium text-slate-700">"Which of those measures had the highest compliance cost?"</p>
          <p className="text-xs text-slate-400">or</p>
          <p className="text-sm font-medium text-slate-700">"Did the state agency agree with the facility's analysis?"</p>
        </div>
        <p className="mt-2">SIP Squirrel remembers context and can answer in depth.</p>
      </>
    ),
    nextLabel: 'Finish →',
  },
  9: {
    targetId: null,
    title: "You're ready!",
    body: "You can start your own research, or replay this tutorial anytime using the ? button in the header.\n\nTip: type @ in the query bar to reference a specific document by name — useful when you want the assistant to prioritize one document in particular.\n\nTip: for broad questions, query the full working group. For targeted questions, narrow to the specific document — it's faster and more accurate.",
    nextLabel: 'Start researching →',
  },
}

const PAD = 10  // px padding around each spotlight cutout
const RADIUS = 10  // border-radius of spotlight cutout

interface Rect { top: number; left: number; width: number; height: number }

function getSpotRects(ids: string[]): Rect[] {
  return ids.flatMap((id) => {
    const el = document.querySelector(`[data-tutorial-id="${id}"]`)
    if (!el) return []
    const r = el.getBoundingClientRect()
    // Skip elements that are fully off-screen (e.g. closed mobile drawer).
    if (r.right < 0 || r.bottom < 0 || r.left > window.innerWidth || r.top > window.innerHeight) return []
    return [{ top: r.top - PAD, left: r.left - PAD, width: r.width + PAD * 2, height: r.height + PAD * 2 }]
  })
}

interface TutorialOverlayProps {
  onOpenGuide?: () => void
}

export function TutorialOverlay({ onOpenGuide }: TutorialOverlayProps) {
  const { step, advance, exit, pendingInject } = useTutorial()
  const [rects, setRects] = useState<Rect[]>([])
  const rafRef = useRef<number | null>(null)

  // Drag state — offset from auto-calculated position.
  const [dragOffset, setDragOffset] = useState({ x: 0, y: 0 })
  const [isDragging, setIsDragging] = useState(false)
  const dragStartRef = useRef<DragStart | null>(null)

  // Reset drag offset whenever the step changes so each step auto-positions fresh.
  useEffect(() => { setDragOffset({ x: 0, y: 0 }) }, [step])

  function handleDragPointerDown(e: React.PointerEvent) {
    e.currentTarget.setPointerCapture(e.pointerId)
    dragStartRef.current = { startX: e.clientX, startY: e.clientY, baseX: dragOffset.x, baseY: dragOffset.y }
    setIsDragging(true)
  }

  function handleDragPointerMove(e: React.PointerEvent) {
    if (!dragStartRef.current) return
    setDragOffset({
      x: dragStartRef.current.baseX + (e.clientX - dragStartRef.current.startX),
      y: dragStartRef.current.baseY + (e.clientY - dragStartRef.current.startY),
    })
  }

  function handleDragPointerUp() {
    dragStartRef.current = null
    setIsDragging(false)
  }

  const isGate = GATE_STEPS.has(step)
  const config = step ? STEPS[step] : null

  // For step 4: only show the send-button spotlight once typing has completed.
  const effectiveIds = useCallback((): string[] => {
    if (!config?.targetId) return []
    const ids = Array.isArray(config.targetId) ? config.targetId : [config.targetId]
    if (step === 4 && pendingInject !== null) {
      // Typing still in progress — don't highlight send button yet.
      return ids.filter((id) => id !== 'send-button')
    }
    return ids
  }, [config, step, pendingInject])

  // Track bounding rects on every animation frame so spotlights follow layout shifts.
  // Self-referencing rAF loop — the function reference is stable within the closure.
  /* eslint-disable react-hooks/immutability */
  const updateRects = useCallback(() => {
    setRects(getSpotRects(effectiveIds()))
    rafRef.current = requestAnimationFrame(updateRects)
  }, [effectiveIds])
  /* eslint-enable react-hooks/immutability */

  useEffect(() => {
    if (!step) { setRects([]); return }
    rafRef.current = requestAnimationFrame(updateRects)
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current)
    }
  }, [step, updateRects])

  if (!step || !config) return null

  // Steps 5+ show the page normally — no overlay, no shading, just the tooltip.
  const overlayActive = step < 5

  const hasRects = rects.length > 0

  // Use the first rect for tooltip positioning.
  const primary = rects[0] ?? null

  const spaceRight = primary ? window.innerWidth - (primary.left + primary.width) - 12 : 0
  const spaceBelow = primary ? window.innerHeight - (primary.top + primary.height) : 999
  const spaceAbove = primary ? primary.top : 999
  const positionRight = primary !== null && spaceRight >= 340
  const tooltipBelow = !primary || spaceBelow > 180
  const noRoom = primary !== null && !positionRight && spaceBelow <= 180 && spaceAbove < 200

  // Step 3 on mobile: the sidebar drawer is open and the bundle header is near
  // the top of the drawer. Pin the tooltip to the bottom so it doesn't obscure
  // the spotlit element the user needs to tap.
  const pinToBottom = step === 3 && primary !== null && primary.top < window.innerHeight * 0.5

  const tooltipTop = pinToBottom
    ? window.innerHeight - 280
    : primary
      ? positionRight
        ? Math.max(12, Math.min(window.innerHeight - 220, primary.top + primary.height / 2))
        : noRoom
          ? window.innerHeight / 2
          : (tooltipBelow ? primary.top + primary.height + 12 : primary.top - 12)
      : '50%'
  const tooltipLeft = primary
    ? positionRight
      ? primary.left + primary.width + 12
      : Math.max(12, Math.min(window.innerWidth - 340, primary.left))
    : '50%'
  const tooltipTransform = pinToBottom
    ? undefined
    : primary
      ? positionRight || noRoom
        ? 'translateY(-50%)'
        : (tooltipBelow ? undefined : 'translateY(-100%)')
      : 'translate(-50%, -50%)'

  const W = window.innerWidth
  const H = window.innerHeight

  return (
    <>
      {/* Dark overlay + spotlights — only for steps 1–4 */}
      {overlayActive && (
        <>
          {/* Pointer-events layer: blocks clicks on non-gate steps.
              z-[55] sits above the mobile sidebar drawer (z-50) so the overlay
              covers the drawer on non-gate steps. Gate steps use pointerEvents:none
              so users can still interact with the spotlighted drawer content. */}
          <div
            className="fixed inset-0 z-[55]"
            style={{ pointerEvents: isGate ? 'none' : 'auto' }}
          />

          {/* SVG overlay: single dark layer with transparent holes for each spotlight.
              zIndex 56 > drawer z-50, so the dark layer covers the drawer; spotlight
              cutouts (mask) reveal drawer content through the transparent holes. */}
          <svg
            style={{ position: 'fixed', inset: 0, zIndex: 56, pointerEvents: 'none' }}
            width={W}
            height={H}
          >
            <defs>
              <mask id="tutorial-mask">
                {/* White = show dark overlay; black = transparent cutout */}
                <rect width={W} height={H} fill="white" />
                {rects.map((r, i) => (
                  <rect key={i} x={r.left} y={r.top} width={r.width} height={r.height} rx={RADIUS} fill="black" />
                ))}
              </mask>
            </defs>

            {hasRects ? (
              <rect width={W} height={H} fill="rgba(15, 23, 42, 0.75)" mask="url(#tutorial-mask)" />
            ) : (
              <rect width={W} height={H} fill="rgba(15, 23, 42, 0.75)" />
            )}

            {/* Blue outline rings around each spotlight */}
            {rects.map((r, i) => (
              <rect
                key={i}
                x={r.left}
                y={r.top}
                width={r.width}
                height={r.height}
                rx={RADIUS}
                fill="none"
                stroke="rgba(107, 122, 42, 0.6)"
                strokeWidth={2}
              />
            ))}
          </svg>
        </>
      )}

      {/* Tooltip bubble */}
      <div
        style={{
          position: 'fixed',
          top: (typeof tooltipTop === 'number' ? tooltipTop : window.innerHeight / 2) + dragOffset.y,
          left: (typeof tooltipLeft === 'number' ? tooltipLeft : window.innerWidth / 2) + dragOffset.x,
          transform: tooltipTransform,
          zIndex: 60,
          width: 320,
          pointerEvents: 'auto',
        }}
        className="rounded-xl bg-white shadow-2xl ring-1 ring-slate-200"
      >
        {/* Drag handle — the entire header area */}
        <div
          onPointerDown={handleDragPointerDown}
          onPointerMove={handleDragPointerMove}
          onPointerUp={handleDragPointerUp}
          onPointerCancel={handleDragPointerUp}
          style={{ touchAction: 'none' }}
          className={`relative select-none rounded-t-xl px-5 pt-4 pb-2 ${isDragging ? 'cursor-grabbing' : 'cursor-grab'}`}
        >
          {/* Exit button */}
          <button
            onClick={exit}
            onPointerDown={(e) => e.stopPropagation()}
            title="Exit tutorial"
            className="absolute right-3 top-3 rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
          >
            <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>

          <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-[#6B7A2A]">
            Step {step} of 9
          </p>

          <h3 className="mb-0 pr-6 text-sm font-bold text-slate-800">{config.title}</h3>
        </div>

        <div className="px-5 pb-5">

          <div className="text-xs leading-relaxed text-slate-600 whitespace-pre-line">
            {config.body}
          </div>

          {config.nextLabel && (
            <div className="mt-4 flex flex-col gap-2">
              {step === 9 && onOpenGuide && (
                <button
                  onClick={() => { advance(); onOpenGuide() }}
                  className="w-full rounded-lg border border-[#6B7A2A] px-4 py-2 text-xs font-semibold text-[#6B7A2A] transition-colors hover:bg-[#6B7A2A]/10"
                >
                  Read Research Guide
                </button>
              )}
              <button
                onClick={advance}
                className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-[#5a6622]"
              >
                {config.nextLabel}
              </button>
            </div>
          )}

          {isGate && (
            <p className="mt-3 text-center text-xs text-slate-400 italic">
              {step === 5 ? 'Waiting for answer to complete…' : 'Waiting for your action…'}
            </p>
          )}
        </div>
      </div>
    </>
  )
}
