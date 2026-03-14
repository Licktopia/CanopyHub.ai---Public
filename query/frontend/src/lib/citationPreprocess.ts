/**
 * Citation preprocessing for LLM answer text.
 *
 * The LLM is instructed to cite sources using `[Excerpt N]` markers, but it
 * sometimes generates alternative formats:
 *   - `[label](#source-N)`   — markdown link with a self-chosen label
 *   - `[label]](#source-N)`  — double-bracket variant (extra `]` before `(`)
 *   - `(#source-N)`          — bare anchor with no label
 *   - `[label] [label]](#source-N)` — duplicated bracket with link on second
 *   - `p. X · Section`       — bare page reference with no link anchor at all
 *
 * This module normalizes ALL citation formats into `[label](#source-N)`
 * markdown links, where the label is built from the source's page number and
 * section title. react-markdown renders these as `<a>` elements, which
 * MessageBubble's custom `a` renderer intercepts and displays as clickable
 * citation badges.
 *
 * The "permanent" strategy is format-agnostic: rather than requiring the model
 * to use a single citation format, the preprocessing handles whatever the model
 * produces — including bare page references resolved via a reverse page-number
 * index built from allSources.
 */
import type { SourceChunk } from '@/types/api'

const CHUNK_TYPE_LABEL: Record<string, string> = {
  table:              'Table',
  table_description:  'Table',
  figure_description: 'Figure',
}

/**
 * Extract the table identifier (e.g. "Table 6.4-1") from chunk text.
 *
 * Returns null when no numbered table reference is found, so callers can fall
 * back to the generic "Table" label.
 */
export function extractTableNumber(text: string): string | null {
  const m = text.match(/\bTable\s+\d+(?:[.\-]\d+)*/i)
  return m ? m[0] : null
}

/** Truncate a string to maxLen, appending … if cut. */
function truncate(s: string, maxLen: number): string {
  return s.length <= maxLen ? s : s.slice(0, maxLen).trimEnd() + '…'
}

// ---------------------------------------------------------------------------
// Page-number reverse index for bare citation resolution
// ---------------------------------------------------------------------------

/**
 * Build a reverse index mapping page numbers to source indices (1-based).
 *
 * Used by resolveBareCitations to map bare "p. X" references back to specific
 * source chunks without needing an explicit #source-N anchor.
 */
export function buildPageIndex(allSources: SourceChunk[]): Map<number, number[]> {
  const index = new Map<number, number[]>()
  for (let i = 0; i < allSources.length; i++) {
    for (const pg of (allSources[i].page_numbers ?? [])) {
      const arr = index.get(pg) ?? []
      arr.push(i + 1) // 1-based excerpt number
      index.set(pg, arr)
    }
  }
  return index
}

/**
 * Resolve a page number (with optional end page) to a unique source index.
 *
 * Returns null if the page number doesn't exist in the index or if multiple
 * sources share the same page number and can't be disambiguated.
 */
export function resolveByPage(
  startPg: number,
  endPg: number | null,
  pageIndex: Map<number, number[]>,
  allSources: SourceChunk[],
): number | null {
  const candidates = pageIndex.get(startPg) ?? []
  if (candidates.length === 0) return null
  if (candidates.length === 1) return candidates[0]

  // Multiple candidates — try to disambiguate with end page
  if (endPg !== null) {
    const filtered = candidates.filter(idx => {
      const pages = allSources[idx - 1].page_numbers ?? []
      return pages.includes(endPg)
    })
    if (filtered.length === 1) return filtered[0]
  }

  return null // Can't disambiguate
}

/** Escape special regex characters in a string. */
function escapeRegex(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * Resolve bare page references ("p. X", "p. X–Y", "p. X · Section") into
 * clickable citation badges by looking up page numbers in allSources.
 *
 * This is the "permanent fix" for models that emit page references without
 * any #source-N anchor. Instead of fighting the model's citation format in
 * the prompt, we accept whatever format it produces and resolve it here.
 *
 * Resolution strategy:
 *   1. Build a page→source reverse index
 *   2. Find all bare "p. X" patterns not already inside [brackets]
 *   3. Look up the page number to find the matching source
 *   4. Consume the optional " · section" text after the page reference
 *   5. Replace the entire match with a citation badge
 *
 * Section text consumption uses three strategies (in priority order):
 *   a. Truncated text ending with "…" — unambiguous boundary
 *   b. Exact match against the source's section_title metadata
 *   c. Title-case word heuristic — consume words that look like part of a
 *      title (uppercase start, or common title particles like "for", "of")
 */
function resolveBareCitations(text: string, allSources: SourceChunk[]): string {
  if (allSources.length === 0) return text

  const pageIndex = buildPageIndex(allSources)

  // Match bare "p. X" or "pp. X" or "p. X–Y" not preceded by [ or (
  const barePageRe = /(?<!\[)(?<!\()(?:^|(?<=[\s.,;:!?)\]>"]))p{1,2}\.\s+(\d+)(?:[–\-](\d+))?/gim

  // Collect all replacements first, then apply in reverse to preserve offsets.
  const replacements: { start: number; end: number; badge: string }[] = []

  let m: RegExpExecArray | null
  while ((m = barePageRe.exec(text)) !== null) {
    const startPg = parseInt(m[1], 10)
    const endPg = m[2] ? parseInt(m[2], 10) : null

    const sourceIdx = resolveByPage(startPg, endPg, pageIndex, allSources)
    if (sourceIdx === null) continue

    let consumeEnd = m.index + m[0].length

    // Check for " · section" after the page reference
    const afterMatch = text.slice(consumeEnd)
    const dotMatch = afterMatch.match(/^\s*·\s*/)
    if (dotMatch) {
      const sectionTextStart = consumeEnd + dotMatch[0].length
      const sectionText = text.slice(sectionTextStart)

      // Strategy (a): section ends with "…" (our truncation marker)
      const truncMatch = sectionText.match(/^[^\n]*?…/)
      if (truncMatch) {
        consumeEnd = sectionTextStart + truncMatch[0].length
      } else {
        // Strategy (b): exact match against source's section title
        const sourceTitle = allSources[sourceIdx - 1].section_title
        let matched = false
        if (sourceTitle) {
          const escaped = escapeRegex(sourceTitle)
          const titleMatch = sectionText.match(new RegExp(`^${escaped}`))
          if (titleMatch) {
            consumeEnd = sectionTextStart + titleMatch[0].length
            matched = true
          }
        }

        // Strategy (c): consume title-case words until a prose word appears.
        // Title words start with uppercase or digit; common particles (for, of,
        // the, and, etc.) are allowed as interior words.  Prose starts when we
        // hit a lowercase word that isn't a known title particle.
        if (!matched) {
          const titleWordsMatch = sectionText.match(
            /^(?:[A-Z0-9(#][^\s,;:!?.]*|for|of|the|and|in|on|to|at|by|or|an?|No\.|per|with|into|from|as|&)(?:(?:\s+[-–]\s*|\s+)(?:[A-Z0-9(#][^\s,;:!?.]*|for|of|the|and|in|on|to|at|by|or|an?|No\.|per|with|into|from|as|&))*/,
          )
          if (titleWordsMatch && titleWordsMatch[0].length > 0) {
            consumeEnd = sectionTextStart + titleWordsMatch[0].length
          }
        }
      }
    }

    replacements.push({
      start: m.index,
      end: consumeEnd,
      badge: buildExcerptLink(String(sourceIdx), allSources),
    })

    // Advance past consumed section text to avoid matching page numbers
    // that are part of a section title (e.g. "CSP No. 0235-01-C")
    barePageRe.lastIndex = consumeEnd
  }

  // Apply replacements in reverse order to preserve string offsets
  let result = text
  for (let i = replacements.length - 1; i >= 0; i--) {
    const { start, end, badge } = replacements[i]
    result = result.slice(0, start) + badge + result.slice(end)
  }

  return result
}

/**
 * Build a markdown link `[label](#source-N)` for the given excerpt number.
 *
 * The label is derived from the source's metadata (page number + section title
 * or chunk type). Falls back to `[Excerpt N]` (plain text, no link) when the
 * source index is out of bounds.
 */
export function buildExcerptLink(numStr: string, allSources: SourceChunk[]): string {
  const idx = parseInt(numStr, 10) - 1
  if (idx < 0 || idx >= allSources.length) return `[Excerpt ${numStr}]`

  const source = allSources[idx]

  // Excel: use the sheet name as the location label; PDF: use page number.
  const pagePart = source.file_format === 'excel'
    ? (source.doc_page_numbers?.[0] ?? '')
    : (source.page_numbers?.length
      ? `p. ${source.page_numbers[0]}${source.page_numbers.length > 1 ? `–${source.page_numbers[source.page_numbers.length - 1]}` : ''}`
      : '')

  let sectionPart: string
  if (source.chunk_type === 'table' || source.chunk_type === 'table_description') {
    sectionPart = extractTableNumber(source.text) ?? CHUNK_TYPE_LABEL[source.chunk_type]
  } else {
    const typeLabel = CHUNK_TYPE_LABEL[source.chunk_type]
    sectionPart = typeLabel ?? truncate(source.section_title ?? '', 35)
  }

  let label: string
  if (pagePart && sectionPart) {
    label = `${pagePart} · ${sectionPart}`
  } else if (pagePart) {
    label = pagePart
  } else if (sectionPart) {
    label = sectionPart
  } else {
    label = `Excerpt ${numStr}`
  }

  return `[${label}](#source-${numStr})`
}

/**
 * Normalize all citation formats in the LLM answer into `[label](#source-N)`
 * markdown links that react-markdown renders as `<a>` elements.
 *
 * Processing order:
 *   Pass 0 — Strip extra `]` from double-bracket forms so they become valid
 *            markdown links even if subsequent regex passes somehow miss them.
 *   Pass 1 — Replace `[label](#source-N)` and `[label]](#source-N)` with
 *            `buildExcerptLink` output (canonical label from source metadata).
 *   Pass 2 — Replace `[Excerpt N]`, `[Excerpts N, M]`, and other bracket
 *            variants with `buildExcerptLink` output.
 *   Pass 3 — Replace bare `(#source-N)` anchors (not preceded by `]`) with
 *            `buildExcerptLink` output.
 *   Pass 4 — Final safety net: replace any remaining `](#source-N)` patterns
 *            that survived all previous passes (e.g. due to unusual nesting).
 */
export function preprocessAnswer(answer: string, allSources: SourceChunk[]): string {
  // Pass -1: Strip the <citations> block emitted after the answer.
  // In streaming mode, tokens arrive before backend parsing runs, so the block
  // may be visible in the raw answer text. Strip it client-side as well.
  answer = answer.replace(/<citations>[\s\S]*?<\/citations>\s*/gi, '').trimEnd()
  // Also strip a partial <citations> block that is still streaming in.
  answer = answer.replace(/<citations>[\s\S]*$/gi, '').trimEnd()

  // Pass 0: Normalize double-bracket forms.
  // The model sometimes emits [label]](#source-N) — an extra `]` before `(`.
  // CommonMark does NOT parse this as a link (confirmed via micromark), so it
  // renders as literal text. Stripping the extra `]` converts it to the valid
  // markdown link form [label](#source-N).
  let result = answer.replace(/\]\]\(#source-/g, '](#source-')

  // Pass 0.5: Remove orphaned bracket labels before citation links.
  // The model sometimes duplicates the label: [label] [label](#source-N).
  // After Pass 0 normalizes ]](#source- to ](#source-, we get:
  //   [label] [label](#source-N)
  // Strip the orphaned [label] that precedes a valid citation link.
  // Only strip if the bracket content looks like a citation label (contains
  // "p." or "·" — patterns specific to our citation format).
  result = result.replace(
    /\[(?:p\.\s*\d+[^\]]*|[^\]]*·[^\]]*)\]\s*(?=\[[^\]]*\]\(#source-\d+\))/g,
    '',
  )

  // Pass 1: Replace markdown links with #source-N href.
  // Matches both [label](#source-N) and any residual [label]](#source-N) that
  // Pass 0 might not have caught (e.g. triple brackets).
  result = result.replace(
    /\[([^\]]*)\]\]?\(#source-(\d+)\)/g,
    (_match, _label: string, numStr: string) => buildExcerptLink(numStr, allSources),
  )

  // Pass 2: Replace canonical [Excerpt N] and deviant forms:
  //   [Excerpts N, M, P]     — plural with multiple comma-separated numbers
  //   [Excerpt N, Pages X-Y] — single with trailing page info
  //   [Excerpts N and M]     — "and"-separated numbers
  //   [Excerpt N/M]          — slash-separated numbers
  // Strategy: capture ALL content inside brackets after "Excerpt(s) ",
  // extract every digit sequence, filter to valid indices, render badges.
  result = result.replace(/\[Excerpts?\s+([^\]]+)\]/gi, (_match, bracketContent: string) => {
    const nums = (bracketContent.match(/\d+/g) ?? []).filter(n => {
      const idx = parseInt(n, 10) - 1
      return idx >= 0 && idx < allSources.length
    })
    if (nums.length === 0) return _match
    return nums.map((n) => buildExcerptLink(n, allSources)).join(' ')
  })

  // Pass 3: Bare (#source-N) anchors NOT preceded by `]`.
  // The lookbehind ensures we don't match the URL part of a properly-formatted
  // [label](#source-N) link (where `]` immediately precedes `(`).
  result = result.replace(
    /(?<!\])\(#source-(\d+)\)/g,
    (_match, numStr: string) => buildExcerptLink(numStr, allSources),
  )

  // Pass 4: Final safety net — catch any remaining `](#source-N)` patterns
  // that somehow survived all previous passes. These would render as literal
  // text in markdown, so we strip the `](#source-N)` and insert a badge.
  // We look for `]` followed by `(#source-N)` that is NOT part of a valid
  // markdown link (i.e., not preceded by `[label`).
  // Detection: if `](#source-N)` still exists and the character two positions
  // before it is NOT `[`, it's a stray reference.
  result = result.replace(
    /\]\(#source-(\d+)\)/g,
    (match, numStr: string, offset: number) => {
      // Walk backward from the `]` to find a matching `[`.
      // If we find one, this is a properly-formatted [label](#source-N) link
      // and should NOT be replaced (it will be rendered by react-markdown).
      const bracketPos = result.lastIndexOf('[', offset - 1)
      if (bracketPos >= 0) {
        // Check there's no `]` between the `[` and our position —
        // that would mean the `[` belongs to a different construct.
        const between = result.slice(bracketPos + 1, offset)
        if (!between.includes(']')) {
          // Properly formed [label](#source-N) — leave it alone
          return match
        }
      }
      // Stray ](#source-N) — replace with badge
      return ' ' + buildExcerptLink(numStr, allSources)
    },
  )

  // Pass 5: Resolve bare page references by page-number lookup.
  // After all #source-N–based passes have run, any remaining "p. X" or
  // "p. X–Y" patterns (with optional " · section" suffix) are bare page
  // references that the model emitted without a link anchor.  Resolve them
  // to the correct source by looking up the page number in allSources.
  result = resolveBareCitations(result, allSources)

  return result
}
