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
    // Prefer: chunk type label > section title > document name.
    // When section_title is absent (no TOC, no in-page headers), fall back to
    // the document name so the badge still tells the lawyer *which* document
    // the excerpt comes from — especially important in multi-document bundles.
    sectionPart = typeLabel
      ?? truncate(source.section_title || source.document_name || '', 35)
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

  // Strip [ and ] from the label — these characters terminate/open markdown
  // link label brackets and produce malformed [label](#source-N) links when
  // a section title extracted from the PDF happens to contain them.
  // e.g. section_title "[TSD for CSP]" → label "p. 1 · [TSD for CSP]" →
  // link "[p. 1 · [TSD for CSP]](#source-N)" is mis-parsed by react-markdown.
  const safeLabel = label.replace(/[\[\]]/g, '')

  return `[${safeLabel}](#source-${numStr})`
}

/**
 * Normalize all citation formats in the LLM answer into `[label](#source-N)`
 * markdown links that react-markdown renders as `<a>` elements.
 *
 * Processing order:
 *   Pass 1 — Anchor-first citation resolution: find every `(#source-N)` anchor
 *            in the text, greedily consume all immediately-preceding `[label]`
 *            groups (separated by whitespace only) and any stray `]`, then
 *            replace the entire span with `buildExcerptLink` output.
 *            Handles all known LLM citation variants in a single pass:
 *              [label](#source-N)           — standard
 *              [label]](#source-N)          — extra ] before (
 *              [label] ](#source-N)         — whitespace + extra ]
 *              [label] [label]](#source-N)  — duplicated label
 *              (#source-N)                  — bare anchor
 *   Pass 2 — Replace `[Excerpt N]`, `[Excerpts N, M]`, and other bracket
 *            variants that lack a `(#source-N)` anchor.
 *   Pass 5 — Resolve bare `p. X` page references via a reverse page-number
 *            index built from allSources.
 */
export function preprocessAnswer(answer: string, allSources: SourceChunk[]): string {
  // Pass -1: Strip the <citations> block emitted after the answer.
  // In streaming mode, tokens arrive before backend parsing runs, so the block
  // may be visible in the raw answer text. Strip it client-side as well.
  answer = answer.replace(/<citations>[\s\S]*?<\/citations>\s*/gi, '').trimEnd()
  // Also strip a partial <citations> block that is still streaming in.
  answer = answer.replace(/<citations>[\s\S]*$/gi, '').trimEnd()

  // Pass 1: Anchor-first — replace every (#source-N) and its surrounding
  // bracket context with a canonical citation badge.
  //
  // `(?:\[[^\]]*\]\s*)*` greedily matches zero-or-more consecutive [label]
  //   groups (no `]` inside each label), each followed by optional whitespace.
  //   This consumes duplicated labels like `[label] [label]` in one shot.
  // `\]?` absorbs a lone stray `]` (the "extra bracket" in ]](#source-N)).
  // `\s*` handles whitespace between a stray `]` and the opening `(`.
  //
  // Because the regex anchors on `(#source-N)`, it never touches regular
  // markdown links like [text](https://...) which don't match that href pattern.
  let result = answer.replace(
    /(?:\[[^\]]*\]\s*)*\]?\s*\(#source-(\d+)\)/g,
    (_match, numStr: string) => buildExcerptLink(numStr, allSources),
  )

  // Pass 2: Replace canonical [Excerpt N] and deviant forms that do NOT
  // include a (#source-N) anchor (those are already resolved by Pass 1):
  //   [Excerpts N, M, P]     — plural with multiple comma-separated numbers
  //   [Excerpt N, Pages X-Y] — single with trailing page info
  //   [Excerpts N and M]     — "and"-separated numbers
  //   [Excerpt N/M]          — slash-separated numbers
  //   [Excerpts N–M]         — en-dash range (e.g. 1–3 → 1, 2, 3)
  //   [Excerpts N-M]         — hyphen range
  //   [Excerpts 1–3 and 7–10] — mixed ranges and individual numbers
  // Strategy: expand any N–M or N-M ranges first, then extract all digit
  // sequences, filter to valid indices, render badges.
  result = result.replace(/\[Excerpts?\s+([^\]]+)\]/gi, (_match, bracketContent: string) => {
    // Expand N–M and N-M ranges into individual numbers before digit extraction.
    // Replace each "N–M" or "N-M" span with "N,N+1,...,M" so the subsequent
    // /\d+/g pass picks up every number in the range.
    const expanded = bracketContent.replace(/(\d+)\s*[–-]\s*(\d+)/g, (_r, a: string, b: string) => {
      const start = parseInt(a, 10)
      const end = parseInt(b, 10)
      if (start >= end || end - start > 50) return _r // sanity guard
      return Array.from({ length: end - start + 1 }, (_, i) => start + i).join(',')
    })
    const nums = (expanded.match(/\d+/g) ?? []).filter(n => {
      const idx = parseInt(n, 10) - 1
      return idx >= 0 && idx < allSources.length
    })
    if (nums.length === 0) return _match
    return nums.map((n) => buildExcerptLink(n, allSources)).join(' ')
  })

  // Pass 5: Resolve bare page references by page-number lookup.
  // After all #source-N–based passes have run, any remaining "p. X" or
  // "p. X–Y" patterns (with optional " · section" suffix) are bare page
  // references that the model emitted without a link anchor.  Resolve them
  // to the correct source by looking up the page number in allSources.
  result = resolveBareCitations(result, allSources)

  // Pass 6: Final double-bracket sweep.
  // Catches any ]](#source-N) patterns left by Pass 2 or Pass 5 when
  // buildExcerptLink produced a label that still contained ] (e.g. from a
  // PDF section title with brackets that slipped past the sanitizer above).
  // Also serves as the safety net for any Pass 1 miss where the LLM itself
  // generated a [label]](#source-N) that Pass 1 failed to normalise.
  //
  // Strategy: strip the extra ] to restore [label](#source-N) — a valid
  // markdown link that react-markdown + the custom `a` renderer then handles.
  result = result.replace(
    /\]\]\s*\(#source-(\d+)\)/g,
    (_match, numStr: string) => `](#source-${numStr})`,
  )

  // Pass 7: Deduplicate adjacent citation badges.
  // When the LLM cites the same excerpt multiple times in a row (e.g.
  // "[Excerpt 3] [Excerpt 3]"), or preprocessing produces duplicate badges,
  // collapse them into a single badge. Only removes exact duplicates that
  // share the same #source-N target and are separated by whitespace only.
  result = result.replace(
    /(\[([^\]]+)\]\(#source-(\d+)\))(?:\s+\[([^\]]+)\]\(#source-(\3)\))+/g,
    '$1',
  )

  return result
}
