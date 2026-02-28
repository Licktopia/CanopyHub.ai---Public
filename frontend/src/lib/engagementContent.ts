/**
 * Engagement Engine content library.
 *
 * Two content shapes:
 *   - PlainPhrase: a plain string shown as-is
 *   - Quote: { text, author } rendered with italic text and dimmed attribution
 *
 * Two-layer rotation system:
 *   - Main pool: always active, seeded by date for daily consistency
 *   - Daily theme: one theme active per day, one item guaranteed per rotation cycle
 *
 * Turbulence meter: active during tool_calls_processing only.
 * Each tier has a fixed stylistic register and a small pool of options —
 * one is picked randomly when the threshold is crossed, then locked in.
 */

export type Quote = { text: string; author: string }
export type EngagementPhrase = string | Quote

export function isQuote(phrase: EngagementPhrase): phrase is Quote {
  return typeof phrase === 'object'
}

// ---------------------------------------------------------------------------
// Turbulence meter
// ---------------------------------------------------------------------------

export interface TurbulenceTier {
  minMs: number
  maxMs: number
  options: string[]
}

export const TURBULENCE_TIERS: TurbulenceTier[] = [
  {
    minMs: 20000,
    maxMs: 29999,
    options: ['ROUTING FOR INTERNAL REVIEW', 'AWAITING SIGNATURE'],
  },
  {
    minMs: 40000,
    maxMs: 54999,
    options: ['ADMINISTRATIVE BACKLOG', 'PENDING INTERAGENCY REVIEW'],
  },
  {
    minMs: 65000,
    maxMs: 84999,
    options: [
      'DEEP IN THE ADMINISTRATIVE RECORD',
      'COMPLETENESS DETERMINATION PENDING',
      'AWAITING REGIONAL OFFICE CONCURRENCE',
    ],
  },
  {
    minMs: 95000,
    maxMs: Infinity,
    options: [
      'AWAITING COMMENT ON THE COMMENTS',
      'ADDITIONAL INFORMATION REQUESTED ON THE ADDITIONAL INFORMATION',
    ],
  },
]

// ---------------------------------------------------------------------------
// Main pool — tool_calls_processing (status log)
// Fully random — describes what the retrieval system is doing, not what it's finding.
// ---------------------------------------------------------------------------

export const STATUS_LOG_PHRASES: string[] = [
  'Executing semantic similarity search across the local knowledge base',
  'Re-ranking retrieved document segments for query relevance',
  'Cross-referencing technical amendments with the primary administrative record',
  'Resolving document structure to surface relevant sections',
  'Scanning for evidence of federal approval status in the official record',
  'Filtering retrieved segments by confidence score',
  'Chunking high-density text for vector-space indexing',
  'Mapping jurisdictional overlaps in the administrative record',
  'Isolating the most relevant passages from the document record',
  'Correlating query terms with the indexed knowledge base',
]

// ---------------------------------------------------------------------------
// Main pool — streaming_synthesis (educational)
// Seeded by date — consistent set per day, varies across sessions.
// ---------------------------------------------------------------------------

export const EDUCATIONAL_PHRASES: EngagementPhrase[] = [
  "Lichens are nature's air sensors — they disappear when sulfur dioxide levels get too high",
  'The Clean Air Act was the first major environmental law to include a provision for citizen suits',
  "The 'Great Smog of London' in 1952 was a primary catalyst for modern air quality regulations worldwide",
  "'Class I' areas include National Parks over 6,000 acres, granting them the highest air protection",
  "Rachel Carson's Silent Spring is credited with launching the modern environmental movement in 1962",
  'Before the EPA was created in 1970, environmental regulation was spread across dozens of separate agencies',
  "Sea Otters hold hands while they sleep so they don't drift away",
  { text: 'In every walk with nature, one receives far more than he seeks', author: 'John Muir' },
  {
    text: 'The environment is where we all meet; where we all have a mutual interest; it is the one thing all of us share',
    author: 'Lady Bird Johnson',
  },
  {
    text: 'The more clearly we can focus our attention on the wonders and realities of the universe about us, the less taste we shall have for destruction',
    author: 'Rachel Carson',
  },
  {
    text: "Conservation is a cause that has no end. There is no point at which we will say, 'Our work is finished'",
    author: 'Rachel Carson',
  },
  'The Regional Haze Rule, first published in 1999, requires states to develop long-term plans to restore natural visibility in 156 Class I federal areas',
  "The 1970 Clean Air Act passed the Senate 73-0 — one of the most bipartisan votes in Congressional history",
  'The Donora, Pennsylvania smog disaster of 1948 killed 20 people and sickened half the town — a turning point in American awareness of air pollution',
  'The 1990 Clean Air Act Amendments created the acid rain cap-and-trade program, which reduced SO₂ emissions by more than 90% from 1990 levels',
  'PM2.5 — fine particulate matter smaller than 2.5 micrometers — can penetrate deep into the lungs and enter the bloodstream',
  { text: 'In wilderness is the preservation of the world', author: 'Henry David Thoreau' },
  {
    text: 'Destroying a tropical rainforest for profit is like burning all the paintings of the Louvre to cook dinner',
    author: 'Edward O. Wilson',
  },
]

// ---------------------------------------------------------------------------
// Main pool — streaming_synthesis (personality)
// Fully random.
// ---------------------------------------------------------------------------

export const PERSONALITY_PHRASES: string[] = [
  "I've summarized the 400 pages. You're welcome, bestie",
  "I've read the footnotes so you don't have to",
  "Translating 'Non-Attainment' into 'This air quality is definitely not the vibe'",
  'Double shot of clarity',
  'Powered by dark roast',
  'Let me cook',
  "Checking the vibes of the 1970 Clean Air Act. It's 'Vintage'",
  'Doing the reading so you can do the lawyering',
  "This document did not come with a map. I'm making one",
  'Finding the needle in a 400-page haystack',
  "SIP happens. Let's make sense of it",
]

// ---------------------------------------------------------------------------
// Completion pool — drawn once when streaming ends naturally
// ---------------------------------------------------------------------------

export const COMPLETION_PHRASES: EngagementPhrase[] = [
  'Summary complete. Slay the day.',
  "Nine out of Ten Park Rangers think you're doing a great job.",
  "I've read the footnotes so you don't have to. You're welcome.",
  'Double shot of clarity, delivered.',
  'The record has been read. The rest is yours.',
  "Go get 'em, counselor.",
  'The documents have been digested. Bon appétit.',
  'Analysis complete. Now go make the argument.',
]

// ---------------------------------------------------------------------------
// Interruption pool — drawn once when the user stops streaming early
// ---------------------------------------------------------------------------

export const INTERRUPTION_PHRASES: string[] = [
  // Dry / procedural
  'Research suspended pending further instruction.',
  'Retrieval aborted. No documents were harmed.',
  // Warm / reassuring
  "No worries — we can pick this up anytime.",
  'Paused. The squirrel will remember where it buried this acorn.',
  "Stopped. The documents aren't going anywhere.",
  'Saved your place. Come back whenever.',
  // Witty / personality
  'Fair enough. The footnotes can wait.',
  'Motion to pause, granted.',
  'The squirrel paused mid-dig. Acorns still there.',
  // Short punchy
  "Paused. Ball's in your court.",
  'Research adjourned.',
]

// ---------------------------------------------------------------------------
// Daily themes
// One theme is active per day. On each synthesis rotation cycle, one item
// from the active theme is guaranteed to appear alongside main pool items.
// ---------------------------------------------------------------------------

const TR_THEME: EngagementPhrase[] = [
  {
    text: 'The conservation of natural resources is the fundamental problem. Unless we solve that problem, it will avail us little to solve all others',
    author: 'Theodore Roosevelt',
  },
  {
    text: 'Here is your country. Cherish these natural wonders, cherish the natural resources, cherish the history and romance as a sacred heritage',
    author: 'Theodore Roosevelt',
  },
  {
    text: 'I recognize the right and duty of this generation to develop and use the natural resources of our land; but I do not recognize the right to waste them',
    author: 'Theodore Roosevelt',
  },
  {
    text: 'The nation behaves well if it treats the natural resources as assets which it must turn over to the next generation increased and not impaired in value',
    author: 'Theodore Roosevelt',
  },
  {
    text: 'Far and away the best prize that life has to offer is the chance to work hard at work worth doing',
    author: 'Theodore Roosevelt',
  },
  'Theodore Roosevelt set aside more federal land for conservation than all previous presidents combined — 230 million acres',
  'Roosevelt established 5 National Parks, 18 National Monuments, and 150 National Forests during his presidency',
  'Roosevelt created the U.S. Forest Service in 1905, appointing Gifford Pinchot as its first chief — establishing that conservation required professional scientific management',
]

const RBG_THEME: EngagementPhrase[] = [
  {
    text: 'Fight for the things that you care about, but do it in a way that will lead others to join you',
    author: 'Ruth Bader Ginsburg',
  },
  {
    text: 'Real change, enduring change, happens one step at a time',
    author: 'Ruth Bader Ginsburg',
  },
  {
    text: "Reacting in anger or annoyance will not advance one's ability to persuade",
    author: 'Ruth Bader Ginsburg',
  },
  {
    text: 'Women belong in all places where decisions are being made',
    author: 'Ruth Bader Ginsburg',
  },
  'Ruth Bader Ginsburg served on the D.C. Circuit Court of Appeals — the same court that hears most EPA regulatory challenges — before her appointment to the Supreme Court',
  'Her dissents were so forceful they directly inspired legislation — the Lilly Ledbetter Fair Pay Act passed in 2009 in direct response to one',
  'RBG did 20 push-ups a day into her 80s. This tool is doing the equivalent right now',
]

const MUIR_THEME: EngagementPhrase[] = [
  { text: 'The mountains are calling and I must go', author: 'John Muir' },
  {
    text: 'When we try to pick out anything by itself, we find it hitched to everything else in the Universe',
    author: 'John Muir',
  },
  {
    text: 'The clearest way into the Universe is through a forest wilderness',
    author: 'John Muir',
  },
  {
    text: 'God has cared for these trees, saved them from drought, disease, avalanches, and a thousand tempering tempests and floods; but he cannot save them from fools',
    author: 'John Muir',
  },
  'John Muir founded the Sierra Club in 1892, which has been a leading voice in environmental litigation ever since',
  "Muir's camping trip with President Roosevelt in Yosemite in 1903 directly influenced the protection of 148 million acres of forest reserves",
]

const LEOPOLD_THEME: EngagementPhrase[] = [
  {
    text: 'A thing is right when it tends to preserve the integrity, stability, and beauty of the biotic community. It is wrong when it tends otherwise',
    author: 'Aldo Leopold',
  },
  {
    text: 'We abuse land because we regard it as a commodity belonging to us. When we see land as a community to which we belong, we may begin to use it with love and respect',
    author: 'Aldo Leopold',
  },
  {
    text: 'There are some who can live without wild things and some who cannot',
    author: 'Aldo Leopold',
  },
  {
    text: 'Conservation is a state of harmony between men and land',
    author: 'Aldo Leopold',
  },
  'Aldo Leopold helped establish the first designated wilderness area in the US — the Gila Wilderness in New Mexico — in 1924, decades before wilderness protection became federal law',
  "Leopold's A Sand County Almanac (1949) introduced the 'land ethic' — the idea that humans are members of, not rulers over, the natural community",
]

const CARSON_THEME: EngagementPhrase[] = [
  {
    text: 'Those who contemplate the beauty of the earth find reserves of strength that will endure as long as life lasts',
    author: 'Rachel Carson',
  },
  {
    text: 'The human race is challenged more than ever before to demonstrate our mastery — not over nature but of ourselves',
    author: 'Rachel Carson',
  },
  "Silent Spring's documentation of DDT's effects on bird populations directly led to the pesticide's ban in 1972 and was a catalyst for the creation of the EPA",
  "Carson testified before Congress in 1963, defending Silent Spring's findings against a $250,000 PR campaign mounted by the chemical industry",
  "Before Silent Spring, Rachel Carson wrote three celebrated books about the ocean — establishing her as one of America's great nature writers before she became its most influential environmental voice",
]

const EMERSON_THEME: EngagementPhrase[] = [
  { text: 'In the woods, we return to reason and faith', author: 'Ralph Waldo Emerson' },
  {
    text: 'The creation of a thousand forests is in one acorn',
    author: 'Ralph Waldo Emerson',
  },
  {
    text: 'Nature always wears the colors of the spirit',
    author: 'Ralph Waldo Emerson',
  },
  { text: 'The earth laughs in flowers', author: 'Ralph Waldo Emerson' },
  "Emerson's essay Nature (1836) launched American transcendentalism — the philosophical movement that directly seeded the conservation ethic",
  "Emerson was Henry David Thoreau's mentor; Thoreau's Walden, dedicated to that friendship, became foundational to the environmental movement",
]

const BEYONCE_THEME: EngagementPhrase[] = [
  { text: "I don't like to gamble, but if there's one thing I'm willing to bet on, it's myself", author: 'Beyoncé' },
  { text: "Power's not given to you. You have to take it", author: 'Beyoncé' },
  { text: 'The most alluring thing a woman can have is confidence', author: 'Beyoncé' },
  { text: "Your self-worth is determined by you. You don't have to depend on someone to tell you who you are", author: 'Beyoncé' },
  { text: 'I had to prove myself first before I was taken seriously', author: 'Beyoncé' },
  'Beyoncé holds more Grammys than any artist in history — 32 and counting.',
  'The Renaissance World Tour grossed $580M — the highest-grossing solo tour ever at the time.',
  'Beyoncé filed 14 trademarks before Renaissance dropped. The preparation showed.',
  'She reviews every detail of her productions herself — set design, lighting, costumes, choreography.',
]

const ALL_THEMES: EngagementPhrase[][] = [
  TR_THEME,
  RBG_THEME,
  MUIR_THEME,
  LEOPOLD_THEME,
  CARSON_THEME,
  EMERSON_THEME,
  BEYONCE_THEME,
]

// ---------------------------------------------------------------------------
// Utilities
// ---------------------------------------------------------------------------

/** Deterministic hash of a string → integer (for seeding). */
function hashString(str: string): number {
  let h = 0
  for (let i = 0; i < str.length; i++) {
    h = Math.imul(31, h) + str.charCodeAt(i) | 0
  }
  return h
}

/** Mulberry32 PRNG seeded with an integer. Returns a function producing [0, 1). */
function mulberry32(seed: number): () => number {
  let s = seed
  return () => {
    s |= 0; s = s + 0x6D2B79F5 | 0
    let t = Math.imul(s ^ s >>> 15, 1 | s)
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t
    return ((t ^ t >>> 14) >>> 0) / 4294967296
  }
}

/** Fisher-Yates shuffle using a seeded PRNG. */
function seededShuffle<T>(arr: T[], seed: string): T[] {
  const rng = mulberry32(hashString(seed))
  const result = [...arr]
  for (let i = result.length - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1))
    ;[result[i], result[j]] = [result[j], result[i]]
  }
  return result
}

/** Pick a random element from an array. */
export function pickRandom<T>(arr: T[]): T {
  return arr[Math.floor(Math.random() * arr.length)]
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Returns the daily theme items for today.
 * The date string seeds the selection so the same theme runs all day.
 */
export function getDailyThemeItems(): EngagementPhrase[] {
  const seed = new Date().toDateString()
  const rng = mulberry32(hashString(seed))
  const index = Math.floor(rng() * ALL_THEMES.length)
  return ALL_THEMES[index]
}

/**
 * Builds the synthesis rotation sequence for a session.
 *
 * Educational phrases are seeded by date for daily consistency.
 * Personality phrases are random.
 * Theme items are interleaved — one theme item for every three pool items —
 * ensuring the daily theme is visible throughout a session.
 */
export function buildSynthesisSequence(): EngagementPhrase[] {
  const seed = new Date().toDateString()
  const educational = seededShuffle(EDUCATIONAL_PHRASES, seed)
  const personality = [...PERSONALITY_PHRASES].sort(() => Math.random() - 0.5)
  const pool = [...educational, ...personality]

  const themeItems = seededShuffle(getDailyThemeItems(), seed + '-theme')

  // Interleave: insert one theme item every 3 pool items
  const result: EngagementPhrase[] = []
  let themeIdx = 0
  pool.forEach((item, i) => {
    result.push(item)
    if ((i + 1) % 3 === 0 && themeIdx < themeItems.length) {
      result.push(themeItems[themeIdx++])
    }
  })
  // Append any remaining theme items
  while (themeIdx < themeItems.length) {
    result.push(themeItems[themeIdx++])
  }

  return result
}

/**
 * Returns the turbulence tier for a given elapsed time in ms, or null if
 * the elapsed time is still in the free-rotation window (< 4s).
 */
export function getTurbulenceTier(elapsedMs: number): TurbulenceTier | null {
  return TURBULENCE_TIERS.find(t => elapsedMs >= t.minMs && elapsedMs <= t.maxMs) ?? null
}

/**
 * Map from TurbulenceTier object → its index in TURBULENCE_TIERS.
 * Used by ThinkingSection to detect when the tier has changed.
 */
export const TURBULENCE_TIERS_INDICES: Map<TurbulenceTier, number> = new Map(
  TURBULENCE_TIERS.map((tier, i) => [tier, i])
)
