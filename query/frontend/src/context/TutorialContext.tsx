/**
 * TutorialContext — step state machine for the onboarding tutorial.
 *
 * The tutorial walks a first-time user through: select scope → submit query →
 * read answer → click citation → view PDF. State is persisted to localStorage
 * so it only auto-offers once per browser.
 *
 * Gate steps (3, 4, 5, 6) advance automatically when the awaited action occurs.
 * Non-gate steps (1, 2, 7, 8, 9) show a "Next" button in the overlay.
 *
 * Usage:
 *   const { step, start, advance, exit, notifyX } = useTutorial()
 */
import { createContext, useContext, useState, useCallback, useRef, useEffect } from 'react'
import type { ReactNode } from 'react'
import type { QueryScope } from '@/types/api'

const STORAGE_KEY = 'tutorial_completed'

export type TutorialStep = null | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9

/** Gate steps require a specific user action to advance (no Next button). */
export const GATE_STEPS = new Set<TutorialStep>([3, 4, 5, 6])

export const TUTORIAL_QUERY =
  `For the Puna Power Plant, extract from the document:\n` +
  `1. Was a Four-Factor Analysis of potential emission reduction measures conducted? ` +
  `If so, by whom (facility owner, state agency, or both)?\n` +
  `2. What emission reduction measures were analyzed?\n` +
  `3. For each measure, what did the analysis determine regarding the four reasonable ` +
  `progress factors (cost of compliance, time necessary for compliance, energy and ` +
  `non-air quality environmental impacts, remaining useful life)?\n` +
  `4. Which measures, if any, were determined to be reasonable and necessary to make ` +
  `reasonable progress?\n` +
  `5. What emission limits or controls were ultimately proposed or required?`

interface TutorialContextValue {
  step: TutorialStep
  /** True if tutorial_completed is unset — show the welcome modal offer. */
  showWelcomeModal: boolean
  dismissWelcomeModal: () => void
  start: () => void
  advance: () => void
  exit: () => void
  /** Gate callbacks — call these from the relevant parts of the app. */
  notifyScopeSelected: (scope: QueryScope, valid?: boolean) => void
  notifyQuerySubmitted: () => void
  notifyAnswerComplete: () => void
  notifyCitationClicked: () => void
  /** Set by the context when step 4 starts — QueryBar animates this in. */
  pendingInject: string | null
  clearPendingInject: () => void
}

const TutorialContext = createContext<TutorialContextValue | null>(null)

interface TutorialProviderProps {
  children: ReactNode
  /** Called when the tutorial is completed or dismissed — use to sync with server. */
  onComplete?: () => void
  /** When set by server profile, overrides localStorage for initial state. */
  serverTutorialCompleted?: boolean
}

export function TutorialProvider({ children, onComplete, serverTutorialCompleted }: TutorialProviderProps) {
  const [step, setStep] = useState<TutorialStep>(null)
  const stepRef = useRef(step)
  useEffect(() => { stepRef.current = step }, [step])
  const [showWelcomeModal, setShowWelcomeModal] = useState(
    () => serverTutorialCompleted !== undefined
      ? !serverTutorialCompleted
      : !localStorage.getItem(STORAGE_KEY),
  )
  const [pendingInject, setPendingInject] = useState<string | null>(null)

  const complete = useCallback(() => {
    localStorage.setItem(STORAGE_KEY, 'true')
    setStep(null)
    setShowWelcomeModal(false)
    setPendingInject(null)
    onComplete?.()
  }, [onComplete])

  const start = useCallback(() => {
    setShowWelcomeModal(false)
    setStep(1)
  }, [])

  const advance = useCallback(() => {
    setStep((prev) => {
      if (prev === null) return null
      if (prev === 9) { complete(); return null }
      const next = (prev + 1) as TutorialStep
      if (next === 4) setPendingInject(TUTORIAL_QUERY)
      return next
    })
  }, [complete])

  const exit = useCallback(() => {
    complete()
  }, [complete])

  const dismissWelcomeModal = useCallback(() => {
    localStorage.setItem(STORAGE_KEY, 'true')
    setShowWelcomeModal(false)
    onComplete?.()
  }, [onComplete])

  // ── Gate callbacks ──────────────────────────────────────────────────────────

  const notifyScopeSelected = useCallback((_scope: QueryScope, valid = true) => {
    if (!valid || stepRef.current !== 3) return
    setStep(4)
    setPendingInject(TUTORIAL_QUERY)
  }, [])

  const notifyQuerySubmitted = useCallback(() => {
    setStep((prev) => (prev === 4 ? 5 : prev))
    setPendingInject(null)
  }, [])

  const notifyAnswerComplete = useCallback(() => {
    setStep((prev) => (prev === 5 ? 6 : prev))
  }, [])

  const notifyCitationClicked = useCallback(() => {
    setStep((prev) => (prev === 6 ? 7 : prev))
  }, [])

  const clearPendingInject = useCallback(() => {
    setPendingInject(null)
  }, [])

  return (
    <TutorialContext.Provider
      value={{
        step,
        showWelcomeModal,
        dismissWelcomeModal,
        start,
        advance,
        exit,
        notifyScopeSelected,
        notifyQuerySubmitted,
        notifyAnswerComplete,
        notifyCitationClicked,
        pendingInject,
        clearPendingInject,
      }}
    >
      {children}
    </TutorialContext.Provider>
  )
}

export function useTutorial(): TutorialContextValue {
  const ctx = useContext(TutorialContext)
  if (!ctx) throw new Error('useTutorial must be used within <TutorialProvider>')
  return ctx
}
