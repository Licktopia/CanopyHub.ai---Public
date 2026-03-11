/**
 * Citation preprocessing for LLM answer text.
 *
 * The LLM is instructed to cite sources using `[Excerpt N]` markers, but it
 * sometimes generates alternative formats:
 *   - `[label](#source-N)`   — markdown link with a self-chosen label
 *   - `[label]](#source-N)`  — double-bracket variant (extra `]` before `(`)
 *   - `(#source-N)`          — bare anchor with no label
 *
 * This module normalizes ALL citation formats into `[label](#source-N)`
 * markdown links, where the label is built from the source's page number and
 * section title. react-markdown renders these as `<a>` elements, which
 * MessageBubble's custom `a` renderer intercepts and displays as clickable
 * citation badges.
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

  return result
}
