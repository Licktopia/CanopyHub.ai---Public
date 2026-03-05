/**
 * TutorialOverlay — spotlight + tooltip for each tutorial step.
 *
 * Spotlight technique: a positioned div matching the target element's bounding
 * rect, with a large box-shadow covering the rest of the screen. The tooltip
 * is positioned above or below the spotlight based on available space.
 *
 * Gate steps (pointer-events: none on background) let the user interact with
 * the highlighted element directly. Non-gate steps block background interaction
 * until the user clicks the Next button.
 */
import { useEffect, useRef, useState, useCallback } from 'react'
import { useTutorial, GATE_STEPS, type TutorialStep } from '@/context/TutorialContext'

interface StepConfig {
  targetId: string | null
  title: string
  body: string
  nextLabel: string | null  // null = gate step
}

const STEPS: Record<NonNullable<TutorialStep>, StepConfig> = {
  1: {
    targetId: null,
    title: 'Welcome to SIP Squirrel',
    body: 'This tutorial walks you through querying a real Regional Haze SIP document and finding answers with exact citations. It takes about 2 minutes.',
    nextLabel: "Let's go →",
  },
  2: {
    targetId: 'document-sidebar',
    title: 'Document Library',
    body: 'This is your document library. Before asking a question, choose your scope — what documents to search.\n\nA document group searches all files in a filing together. A single document narrows your search to just that file.',
    nextLabel: 'Got it →',
  },
  3: {
    targetId: 'hawaii-bundle-header',
    title: 'Select a scope',
    body: 'Select the Hawaii Regional Haze SIP document group to scope your query to the full filing.',
    nextLabel: null,
  },
  4: {
    targetId: 'query-input',
    title: 'Ask a question',
    body: "I've entered a real query for you — the kind of question a lawyer would ask about a facility in this SIP. Press Enter or click the send button to run it.",
    nextLabel: null,
  },
  5: {
    targetId: 'conversation-area',
    title: 'Searching the document…',
    body: 'The analyzer is searching the document and composing an answer with citations. This usually takes 10–30 seconds.',
    nextLabel: null,
  },
  6: {
    targetId: 'citation-view-btn',
    title: 'Citation tags',
    body: 'The answer includes citation tags linked to exact passages in the document. Click the View button to open the PDF viewer and see the highlighted source text.',
    nextLabel: null,
  },
  7: {
    targetId: 'pdf-viewer',
    title: 'PDF Viewer',
    body: 'The PDF viewer jumps directly to the cited page and highlights the passage the answer was drawn from. You can scroll, navigate pages, and verify every claim against the source document.',
    nextLabel: 'Got it →',
  },
  8: {
    targetId: 'query-input',
    title: 'Follow-up questions',
    body: 'You can continue the conversation. Try:\n"Which of those measures had the highest compliance cost?"\nor\n"Did the state agency agree with the facility\'s analysis?"\n\nThe analyzer remembers context and can answer in depth.',
    nextLabel: 'Finish →',
  },
  9: {
    targetId: null,
    title: "You're ready!",
    body: "You can start your own research, or replay this tutorial anytime using the ? button in the header.",
    nextLabel: 'Start researching →',
  },
}

const PAD = 10  // px padding around the spotlight cutout

interface Rect { top: number; left: number; width: number; height: number }

function getRect(targetId: string | null): Rect | null {
  if (!targetId) return null
  const el = document.querySelector(`[data-tutorial-id="${targetId}"]`)
  if (!el) return null
  const r = el.getBoundingClientRect()
  return { top: r.top, left: r.left, width: r.width, height: r.height }
}

export function TutorialOverlay() {
  const { step, advance, exit } = useTutorial()
  const [rect, setRect] = useState<Rect | null>(null)
  const rafRef = useRef<number | null>(null)

  const isGate = GATE_STEPS.has(step)
  const config = step ? STEPS[step] : null

  // Track the target element's bounding rect on every animation frame so the
  // spotlight follows layout shifts (sidebar collapse, PDF panel opening, etc.)
  const updateRect = useCallback(() => {
    if (!config) return
    const r = getRect(config.targetId)
    setRect(r)
    rafRef.current = requestAnimationFrame(updateRect)
  }, [config])

  useEffect(() => {
    if (!step) { setRect(null); return }
    rafRef.current = requestAnimationFrame(updateRect)
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current)
    }
  }, [step, updateRect])

  if (!step || !config) return null

  const spotTop  = rect ? rect.top  - PAD : 0
  const spotLeft = rect ? rect.left - PAD : 0
  const spotW    = rect ? rect.width  + PAD * 2 : 0
  const spotH    = rect ? rect.height + PAD * 2 : 0

  // Position tooltip below spotlight by default; flip above if near bottom of screen.
  // If the target fills most of the viewport (e.g. the sidebar), neither above nor
  // below has room — centre the tooltip vertically in the viewport instead.
  const spaceBelow = rect ? window.innerHeight - (rect.top + rect.height + PAD) : 999
  const spaceAbove = rect ? rect.top - PAD : 999
  const tooltipBelow = !rect || spaceBelow > 180
  const noRoom = rect !== null && spaceBelow <= 180 && spaceAbove < 200

  const tooltipTop = rect
    ? noRoom
      ? window.innerHeight / 2
      : (tooltipBelow ? spotTop + spotH + 12 : spotTop - 12)
    : '50%'
  const tooltipLeft = rect
    ? Math.max(12, Math.min(window.innerWidth - 340, spotLeft))
    : '50%'
  const tooltipTransform = rect
    ? noRoom
      ? 'translateY(-50%)'
      : (tooltipBelow ? undefined : 'translateY(-100%)')
    : 'translate(-50%, -50%)'

  return (
    <>
      {/* Dark overlay — pointer-events blocks clicks on non-gate steps */}
      <div
        className="fixed inset-0 z-40"
        style={{ pointerEvents: isGate ? 'none' : 'auto' }}
        onClick={isGate ? undefined : undefined}
      />

      {/* Spotlight cutout — box-shadow creates the dark vignette */}
      {rect && (
        <div
          style={{
            position: 'fixed',
            top: spotTop,
            left: spotLeft,
            width: spotW,
            height: spotH,
            boxShadow: '0 0 0 9999px rgba(15, 23, 42, 0.75)',
            borderRadius: 10,
            pointerEvents: 'none',
            zIndex: 41,
            outline: '2px solid rgba(96, 165, 250, 0.6)',
          }}
        />
      )}

      {/* Centered dark overlay when no target (steps 1, 9) */}
      {!rect && (
        <div className="fixed inset-0 z-41 bg-slate-900/75" style={{ zIndex: 41 }} />
      )}

      {/* Tooltip bubble */}
      <div
        style={{
          position: 'fixed',
          top: tooltipTop,
          left: tooltipLeft,
          transform: tooltipTransform,
          zIndex: 50,
          width: 320,
          pointerEvents: 'auto',
        }}
        className="rounded-xl bg-white p-5 shadow-2xl ring-1 ring-slate-200"
      >
        {/* Exit button */}
        <button
          onClick={exit}
          title="Exit tutorial"
          className="absolute right-3 top-3 rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
        >
          <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>

        {/* Step counter */}
        <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-blue-500">
          Step {step} of 9
        </p>

        <h3 className="mb-2 pr-6 text-sm font-bold text-slate-800">{config.title}</h3>

        <p className="text-xs leading-relaxed text-slate-600 whitespace-pre-line">
          {config.body}
        </p>

        {config.nextLabel && (
          <button
            onClick={advance}
            className="mt-4 w-full rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-blue-700"
          >
            {config.nextLabel}
          </button>
        )}

        {isGate && (
          <p className="mt-3 text-center text-xs text-slate-400 italic">
            Waiting for your action…
          </p>
        )}
      </div>
    </>
  )
}
