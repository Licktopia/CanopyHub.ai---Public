/**
 * Animated "thinking word" indicator shown while the LLM is generating a response.
 *
 * Cycles through a list of legal/environmental action words, fading between them
 * every few seconds — styled after Claude's thinking indicator.
 */
import { useState, useEffect } from 'react'

const WORDS = [
  'Protecting', 'Preserving', 'Conserving', 'Safeguarding', 'Restoring',
  'Rehabilitating', 'Reclaiming', 'Remediating', 'Mitigating', 'Preventing',
  'Reducing', 'Improving', 'Enhancing', 'Sustaining', 'Maintaining',
  'Monitoring', 'Measuring', 'Assessing', 'Evaluating', 'Documenting',
  'Enforcing', 'Regulating', 'Guiding', 'Implementing', 'Administering',
  'Authorizing', 'Certifying', 'Reviewing', 'Considering', 'Justifying',
  'Explaining', 'Disclosing', 'Publishing', 'Responding', 'Revising',
  'Supplementing', 'Finalizing', 'Promulgating', 'Interpreting', 'Complying',
  'Decarbonizing', 'Transitioning', 'Adapting', 'Offsetting', 'Managing',
  'Planning', 'Forecasting', 'Coordinating', 'Innovating', 'Investing',
  'Modernizing', 'Optimizing', 'Balancing', 'Stewarding', 'Defending',
  'Advocating', 'Representing', 'Engaging', 'Empowering', 'Educating',
  'Informing', 'Consulting', 'Collaborating', 'Respecting', 'Honoring',
  'Upholding', 'Aligning', 'Advancing', 'Anticipating', 'Assisting',
  'Benefiting', 'Building', 'Clarifying', 'Cultivating', 'Cooperating',
  'Developing', 'Directing', 'Encouraging', 'Enabling', 'Facilitating',
  'Fostering', 'Harmonizing', 'Integrating', 'Leading', 'Listening',
  'Mobilizing', 'Navigating', 'Partnering', 'Preparing', 'Prioritizing',
  'Reconciling', 'Refining', 'Reinforcing', 'Supporting', 'Strengthening',
  'Streamlining', 'Synthesizing', 'Tracking', 'Training', 'Translating',
  'Updating', 'Validating', 'Verifying', 'Volunteering', 'Welcoming',
]

function pickRandom(exclude?: string): string {
  const pool = exclude ? WORDS.filter((w) => w !== exclude) : WORDS
  return pool[Math.floor(Math.random() * pool.length)]
}

/** Sparkle icon — matches the Claude thinking aesthetic. */
function SparkleIcon() {
  return (
    <svg
      className="h-3.5 w-3.5 shrink-0 text-blue-400"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
    >
      {/* Four-pointed star / sparkle */}
      <path d="M12 1.5l1.8 8.1 8.2 1.9-8.2 1.9L12 21.5l-1.8-8.1L2 11.5l8.2-1.9z" />
    </svg>
  )
}

export function StreamingIndicator() {
  const [word, setWord] = useState(() => pickRandom())
  const [fading, setFading] = useState(false)

  useEffect(() => {
    const id = setInterval(() => {
      // Fade out → swap word → fade in
      setFading(true)
      const swapId = setTimeout(() => {
        setWord((prev) => pickRandom(prev))
        setFading(false)
      }, 250)
      return () => clearTimeout(swapId)
    }, 2500)

    return () => clearInterval(id)
  }, [])

  return (
    <div
      className={`flex items-center gap-1.5 py-1 text-sm text-slate-500 transition-opacity duration-250 ${fading ? 'opacity-0' : 'opacity-100'}`}
    >
      <SparkleIcon />
      <span>
        {word}
        <span className="tracking-widest">...</span>
      </span>
    </div>
  )
}
