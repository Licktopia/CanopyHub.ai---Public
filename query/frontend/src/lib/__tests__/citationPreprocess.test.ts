/**
 * Tests for citation preprocessing — the pipeline that normalizes LLM citation
 * formats into clickable [label](#source-N) markdown links.
 *
 * The LLM is instructed to use [Excerpt N] but frequently generates alternative
 * formats. These tests verify that ALL formats are caught and converted.
 */
import { describe, it, expect } from 'vitest'
import {
  buildExcerptLink,
  buildPageIndex,
  extractTableNumber,
  preprocessAnswer,
  resolveByPage,
} from '../citationPreprocess'
import type { SourceChunk } from '@/types/api'

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Build a minimal SourceChunk for testing. */
function makeSource(overrides: Partial<SourceChunk> = {}): SourceChunk {
  return {
    chunk_id: 'chunk-1',
    document_id: 'doc-1',
    document_name: 'Test Document',
    text: 'Some chunk text',
    page_numbers: [42],
    doc_page_numbers: ['42'],
    section_title: 'Test Section',
    chunk_type: 'text',
    ...overrides,
  }
}

/** Build an allSources array with N sources. */
function makeSources(n: number): SourceChunk[] {
  return Array.from({ length: n }, (_, i) =>
    makeSource({
      chunk_id: `chunk-${i + 1}`,
      page_numbers: [100 + i],
      section_title: `Section ${i + 1}`,
    }),
  )
}

// ---------------------------------------------------------------------------
// extractTableNumber
// ---------------------------------------------------------------------------

describe('extractTableNumber', () => {
  it('extracts simple table number', () => {
    expect(extractTableNumber('Table 6.1-2 summary')).toBe('Table 6.1-2')
  })

  it('extracts table number from markdown row', () => {
    expect(extractTableNumber('| Table 6.4-1 Summary | | |')).toBe('Table 6.4-1')
  })

  it('returns null when no table number', () => {
    expect(extractTableNumber('No table here')).toBeNull()
  })
})

// ---------------------------------------------------------------------------
// buildExcerptLink
// ---------------------------------------------------------------------------

describe('buildExcerptLink', () => {
  it('returns fallback for out-of-bounds index', () => {
    expect(buildExcerptLink('5', [])).toBe('[Excerpt 5]')
    expect(buildExcerptLink('0', makeSources(3))).toBe('[Excerpt 0]')
    expect(buildExcerptLink('99', makeSources(3))).toBe('[Excerpt 99]')
  })

  it('builds label from page + section', () => {
    const sources = [makeSource({ page_numbers: [376], section_title: 'TSD for CSP' })]
    expect(buildExcerptLink('1', sources)).toBe('[p. 376 · TSD for CSP](#source-1)')
  })

  it('falls back to document name when section title is empty', () => {
    const sources = [makeSource({ page_numbers: [10], section_title: '', document_name: 'Hawaii SIP' })]
    expect(buildExcerptLink('1', sources)).toBe('[p. 10 · Hawaii SIP](#source-1)')
  })

  it('uses page only when both section title and document name are empty', () => {
    const sources = [makeSource({ page_numbers: [10], section_title: '', document_name: '' })]
    expect(buildExcerptLink('1', sources)).toBe('[p. 10](#source-1)')
  })

  it('uses table number from chunk text for table types', () => {
    const sources = [makeSource({
      page_numbers: [94],
      chunk_type: 'table',
      text: '| Table 6.1-2 Summary | data |',
    })]
    expect(buildExcerptLink('1', sources)).toBe('[p. 94 · Table 6.1-2](#source-1)')
  })

  it('uses generic Table label when no table number found', () => {
    const sources = [makeSource({
      page_numbers: [50],
      chunk_type: 'table_description',
      text: 'A description of some table',
    })]
    expect(buildExcerptLink('1', sources)).toBe('[p. 50 · Table](#source-1)')
  })

  it('uses Figure label for figure_description type', () => {
    const sources = [makeSource({
      page_numbers: [75],
      chunk_type: 'figure_description',
      text: 'Figure showing emissions',
    })]
    expect(buildExcerptLink('1', sources)).toBe('[p. 75 · Figure](#source-1)')
  })

  it('truncates long section titles to 35 chars', () => {
    const sources = [makeSource({
      page_numbers: [1],
      section_title: 'A Very Long Section Title That Exceeds The Limit',
    })]
    const result = buildExcerptLink('1', sources)
    expect(result).toContain('…')
    expect(result).toMatch(/^\[p\. 1 · .{1,38}\]\(#source-1\)$/)
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 1: anchor-first citation resolution
// (covers what were previously Passes 0, 0.5, 1, 3, and 4)
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 1 anchor-first (double-bracket forms)', () => {
  const sources = makeSources(20)

  it('normalizes [label]](#source-N) to a valid link', () => {
    const input = 'text [p. 376 · TSD for CSP No. 0235-01-C]](#source-11) more'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain(']](#source-')
    expect(result).toContain('](#source-11)')
  })

  it('handles multiple double-bracket citations on same line', () => {
    const input = '[p. 384 · TSD]](#source-16) [p. 383 · TSD]](#source-17)'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain(']](#source-')
    expect(result).toContain('](#source-16)')
    expect(result).toContain('](#source-17)')
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 1: standard markdown link forms
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 1 anchor-first (markdown links)', () => {
  const sources = makeSources(5)

  it('replaces [label](#source-N) with buildExcerptLink output', () => {
    const input = 'text [custom label](#source-1) more'
    const result = preprocessAnswer(input, sources)
    // Should be replaced by buildExcerptLink using source metadata
    expect(result).toContain('[p. 100 · Section 1](#source-1)')
    expect(result).not.toContain('custom label')
  })

  it('replaces [label]](#source-N) with buildExcerptLink output', () => {
    const input = 'text [custom label]](#source-2) more'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-2)')
    expect(result).not.toContain('custom label')
    expect(result).not.toContain(']](#source-')
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 2: [Excerpt N] variants
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 2 ([Excerpt N] variants)', () => {
  const sources = makeSources(5)

  it('replaces [Excerpt N]', () => {
    const result = preprocessAnswer('See [Excerpt 1].', sources)
    expect(result).toContain('[p. 100 · Section 1](#source-1)')
  })

  it('replaces [Excerpts N, M]', () => {
    const result = preprocessAnswer('See [Excerpts 1, 3].', sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-3)')
  })

  it('replaces [Excerpts N and M]', () => {
    const result = preprocessAnswer('See [Excerpts 2 and 4].', sources)
    expect(result).toContain('](#source-2)')
    expect(result).toContain('](#source-4)')
  })

  it('replaces [Excerpt N, Pages X-Y] (strips page info)', () => {
    const result = preprocessAnswer('See [Excerpt 1, Pages 5-7].', sources)
    // Only excerpt 1 is a valid source index; "5" and "7" are out of range
    expect(result).toContain('](#source-1)')
  })

  it('preserves [Excerpt N] when N is out of range', () => {
    const result = preprocessAnswer('See [Excerpt 99].', sources)
    expect(result).toContain('[Excerpt 99]')
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 1: bare (#source-N) anchors
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 1 anchor-first (bare anchors)', () => {
  const sources = makeSources(5)

  it('replaces (#source-N) not preceded by ]', () => {
    const result = preprocessAnswer('some text (#source-1) here', sources)
    expect(result).toContain('[p. 100 · Section 1](#source-1)')
    expect(result).not.toContain(' (#source-1) ')
  })

  it('does not double-process (#source-N) inside a valid link', () => {
    // After Pass 2, [Excerpt 1] becomes [label](#source-1) — Pass 3 should
    // leave the (#source-1) inside the link alone (it's preceded by ]).
    const result = preprocessAnswer('See [Excerpt 1].', sources)
    // Should have exactly one link, not a double badge
    const linkCount = (result.match(/\(#source-1\)/g) ?? []).length
    expect(linkCount).toBe(1)
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — real-world patterns from production
// ---------------------------------------------------------------------------

describe('preprocessAnswer — production patterns', () => {
  // Sources matching the user's actual data
  const sources = Array.from({ length: 20 }, (_, i) =>
    makeSource({
      chunk_id: `chunk-${i + 1}`,
      page_numbers: [370 + i],
      section_title: i >= 10 ? 'TSD for CSP No. 0235-01-C' : `Section ${i + 1}`,
    }),
  )

  it('handles quote followed by double-bracket citation', () => {
    const input = '"Control measures..." [p. 376 · TSD for CSP No. 0235-01-C]](#source-11)'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain(']](#source-')
    expect(result).toContain('](#source-11)')
  })

  it('handles two double-bracket citations in a row', () => {
    const input = 'schedules. [p. 384 · TSD for CSP No. 0235-01-C]](#source-16) [p. 383 · TSD for CSP No. 0235-01-C]](#source-17)'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain(']](#source-')
    expect(result).toContain('](#source-16)')
    expect(result).toContain('](#source-17)')
  })

  it('handles mix of working and broken citations', () => {
    const input = 'p. 98 text. [Excerpt 1] and [p. 384 · TSD for CSP No. 0235-01-C]](#source-16)'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain(']](#source-')
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-16)')
  })

  it('handles inline plain-text citations with double-bracket citations', () => {
    const input = 'p. 94 · Table 6.1-2 [p. 384 · TSD for CSP No. 0235-01-C]](#source-16) p. 539 · Cost Threshold'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain(']](#source-')
  })

  it('full production response excerpt: no raw (#source-N) in output', () => {
    const input = [
      '"Control measures..." [p. 376 · TSD for CSP No. 0235-01-C]](#source-11)',
      'The DOH-CAB established a cost threshold. [p. 383 · TSD for CSP No. 0235-01-C]](#source-17)',
      'DOH-CAB found this cost close. [p. 384 · TSD for CSP No. 0235-01-C]](#source-16)',
      'schedules. [p. 384 · TSD for CSP No. 0235-01-C]](#source-16) [p. 383 · TSD for CSP No. 0235-01-C]](#source-17)',
      'remaining useful life. [p. 376 · TSD for CSP No. 0235-01-C]](#source-11)',
      'source." p. 98 · Section 1 [p. 384 · TSD for CSP No. 0235-01-C]](#source-16)',
      'DOH-CAB determined. [p. 384 · TSD for CSP No. 0235-01-C]](#source-16)',
    ].join('\n')
    const result = preprocessAnswer(input, sources)
    // No double-bracket ]](#source- should remain
    expect(result).not.toMatch(/\]\]\(#source-/)
    // No bare (#source-N) not part of a link (i.e., not preceded by ])
    expect(result).not.toMatch(/[^\]]\(#source-\d+\)/)
    // All source references should be proper markdown links [label](#source-N)
    const linkMatches = result.match(/\[([^\]]+)\]\(#source-\d+\)/g) ?? []
    expect(linkMatches.length).toBeGreaterThanOrEqual(7)
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — edge cases
// ---------------------------------------------------------------------------

describe('preprocessAnswer — edge cases', () => {
  const sources = makeSources(5)

  it('returns answer unchanged when no citations present', () => {
    const input = 'Just a plain answer with no citations.'
    expect(preprocessAnswer(input, sources)).toBe(input)
  })

  it('handles empty answer', () => {
    expect(preprocessAnswer('', sources)).toBe('')
  })

  it('handles empty allSources — fallback to [Excerpt N]', () => {
    const input = 'See [Excerpt 1] and (#source-2).'
    const result = preprocessAnswer(input, [])
    expect(result).toContain('[Excerpt 1]')
    expect(result).toContain('[Excerpt 2]')
  })

  it('handles (#source-N) with no label at all', () => {
    const result = preprocessAnswer('some text (#source-3) here', sources)
    expect(result).toContain('[p. 102 · Section 3](#source-3)')
  })

  it('handles case-insensitive [excerpt N]', () => {
    const result = preprocessAnswer('[excerpt 1]', sources)
    expect(result).toContain('](#source-1)')
  })

  it('handles [Excerpt N/M] slash-separated', () => {
    const result = preprocessAnswer('[Excerpt 1/2]', sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-2)')
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 2: excerpt range expansion (N–M and N-M)
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 2 (excerpt range expansion)', () => {
  const sources = makeSources(12)

  it('expands [Excerpts 1–3] en-dash range into badges 1, 2, 3', () => {
    const result = preprocessAnswer('See [Excerpts 1–3].', sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-2)')
    expect(result).toContain('](#source-3)')
  })

  it('expands [Excerpts 1-3] hyphen range into badges 1, 2, 3', () => {
    const result = preprocessAnswer('See [Excerpts 1-3].', sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-2)')
    expect(result).toContain('](#source-3)')
  })

  it('expands mixed ranges and individual numbers: [Excerpts 1–3 and 7–10]', () => {
    const result = preprocessAnswer('Found at [Excerpts 1–3 and 7–10].', sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-2)')
    expect(result).toContain('](#source-3)')
    expect(result).toContain('](#source-7)')
    expect(result).toContain('](#source-8)')
    expect(result).toContain('](#source-9)')
    expect(result).toContain('](#source-10)')
    // Should NOT include 4, 5, 6
    expect(result).not.toMatch(/\(#source-4\)/)
    expect(result).not.toMatch(/\(#source-5\)/)
    expect(result).not.toMatch(/\(#source-6\)/)
  })

  it('filters out-of-range numbers after expansion', () => {
    // sources has 12 entries; range 10–15 should only produce 10, 11, 12
    const result = preprocessAnswer('See [Excerpts 10–15].', sources)
    expect(result).toContain('](#source-10)')
    expect(result).toContain('](#source-11)')
    expect(result).toContain('](#source-12)')
    expect(result).not.toMatch(/\(#source-1[3-5]\)/)
  })

  it('ignores reversed ranges (start >= end) and keeps original text', () => {
    // "3–1" is nonsensical — sanity guard should leave it untouched, resulting
    // in only the individual digit sequences 3 and 1 being used (not expanded)
    const result = preprocessAnswer('See [Excerpts 3–1].', sources)
    // Falls through to digit-only extraction: both 3 and 1 are valid
    expect(result).toContain('](#source-3)')
    expect(result).toContain('](#source-1)')
  })
})

// ---------------------------------------------------------------------------
// buildPageIndex / resolveByPage
// ---------------------------------------------------------------------------

describe('buildPageIndex', () => {
  it('maps page numbers to 1-based source indices', () => {
    const sources = [
      makeSource({ page_numbers: [10, 11] }),
      makeSource({ page_numbers: [20] }),
      makeSource({ page_numbers: [10] }), // shares page 10 with source 1
    ]
    const idx = buildPageIndex(sources)
    expect(idx.get(10)).toEqual([1, 3])
    expect(idx.get(11)).toEqual([1])
    expect(idx.get(20)).toEqual([2])
    expect(idx.get(99)).toBeUndefined()
  })
})

describe('resolveByPage', () => {
  const sources = [
    makeSource({ page_numbers: [10, 11] }),
    makeSource({ page_numbers: [20] }),
    makeSource({ page_numbers: [10, 12] }),
  ]
  const pageIdx = buildPageIndex(sources)

  it('resolves unique page to single source', () => {
    expect(resolveByPage(20, null, pageIdx, sources)).toBe(2)
    expect(resolveByPage(11, null, pageIdx, sources)).toBe(1)
    expect(resolveByPage(12, null, pageIdx, sources)).toBe(3)
  })

  it('returns null for ambiguous page', () => {
    expect(resolveByPage(10, null, pageIdx, sources)).toBeNull()
  })

  it('disambiguates with end page', () => {
    expect(resolveByPage(10, 11, pageIdx, sources)).toBe(1)
    expect(resolveByPage(10, 12, pageIdx, sources)).toBe(3)
  })

  it('returns null for unknown page', () => {
    expect(resolveByPage(999, null, pageIdx, sources)).toBeNull()
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 1: duplicated bracket label removal
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 1 anchor-first (duplicated bracket removal)', () => {
  const sources = [
    makeSource({ page_numbers: [376, 377], section_title: 'TSD for CSP No. 0235-01-C' }),
    makeSource({ page_numbers: [384], section_title: 'TSD for CSP No. 0235-01-C' }),
  ]

  it('strips orphaned [p. label] before [label](#source-N)', () => {
    // After Pass 0 normalizes ]](#source- to ](#source-, this pattern becomes:
    // [label] [label](#source-N) — Pass 0.5 should strip the first [label]
    const input = '[p. 376–377 · TSD for CSP No. 0235-01-C] [p. 376–377 · TSD for CSP No. 0235-01-C]](#source-1)'
    const result = preprocessAnswer(input, sources)
    // Should have exactly one badge, no orphaned bracket text
    expect(result).toContain('](#source-1)')
    expect(result).not.toContain('[p. 376–377 · TSD for CSP No. 0235-01-C] [')
    // Count links — should be exactly 1
    const linkCount = (result.match(/\(#source-\d+\)/g) ?? []).length
    expect(linkCount).toBe(1)
  })

  it('strips orphaned [· label] variant', () => {
    const input = '[Section · Details] [p. 384 · TSD](#source-2)'
    const result = preprocessAnswer(input, sources)
    expect(result).not.toContain('[Section · Details]')
    expect(result).toContain('](#source-2)')
  })

  it('strips all immediately-adjacent bracket groups before a citation anchor', () => {
    // Anchor-first: any [label] groups separated from (#source-N) by whitespace
    // only are consumed as part of the citation span, regardless of content.
    // Groups separated by prose text (non-whitespace) are preserved.
    const inputAdjacent = '[some text] [p. 384 · TSD](#source-2)'
    const resultAdjacent = preprocessAnswer(inputAdjacent, sources)
    // [some text] is immediately adjacent (whitespace-only gap) → consumed
    expect(resultAdjacent).not.toContain('[some text]')
    expect(resultAdjacent).toContain('](#source-2)')

    const inputProse = '[some text] as well as [p. 384 · TSD](#source-2)'
    const resultProse = preprocessAnswer(inputProse, sources)
    // [some text] is separated by prose → preserved
    expect(resultProse).toContain('[some text]')
    expect(resultProse).toContain('](#source-2)')
  })

  it('handles whitespace between the two ] in double-bracket form', () => {
    // LLM occasionally emits `] ]` or `]\n]` between the duplicate brackets
    const inputSpace = '[p. 376–377 · TSD for CSP No. 0235-01-C] [p. 376–377 · TSD for CSP No. 0235-01-C] ](#source-1)'
    const resultSpace = preprocessAnswer(inputSpace, sources)
    expect(resultSpace).toContain('](#source-1)')
    const linkCount = (resultSpace.match(/\(#source-\d+\)/g) ?? []).length
    expect(linkCount).toBe(1)
  })

  it('handles [label1] [label2]](#source-N) when Pass 0 already converted it', () => {
    // This is the canonical form AFTER Pass 0 runs on [label] [label]](#source-N)
    const input = '[p. 376–377 · TSD for CSP No. 0235-01-C] [p. 376–377 · TSD for CSP No. 0235-01-C](#source-1)'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-1)')
    expect(result).not.toContain('[p. 376–377 · TSD for CSP No. 0235-01-C] [')
    const linkCount = (result.match(/\(#source-\d+\)/g) ?? []).length
    expect(linkCount).toBe(1)
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 7: adjacent citation deduplication
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 7 (adjacent badge dedup)', () => {
  const sources = makeSources(5)

  it('collapses two identical adjacent badges into one', () => {
    const input = 'text [Excerpt 1] [Excerpt 1] more'
    const result = preprocessAnswer(input, sources)
    const linkCount = (result.match(/\(#source-1\)/g) ?? []).length
    expect(linkCount).toBe(1)
  })

  it('collapses three identical adjacent badges into one', () => {
    const input = 'text [Excerpt 2] [Excerpt 2] [Excerpt 2] more'
    const result = preprocessAnswer(input, sources)
    const linkCount = (result.match(/\(#source-2\)/g) ?? []).length
    expect(linkCount).toBe(1)
  })

  it('preserves different adjacent badges', () => {
    const input = 'text [Excerpt 1] [Excerpt 2] more'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-2)')
  })

  it('preserves same badge when separated by text', () => {
    const input = 'text [Excerpt 1] and also [Excerpt 1] more'
    const result = preprocessAnswer(input, sources)
    const linkCount = (result.match(/\(#source-1\)/g) ?? []).length
    expect(linkCount).toBe(2)
  })
})

// ---------------------------------------------------------------------------
// preprocessAnswer — Pass 5: bare page reference resolution
// ---------------------------------------------------------------------------

describe('preprocessAnswer — Pass 5 (bare page references)', () => {
  // Sources with known page numbers for the reverse index
  const sources = [
    makeSource({ page_numbers: [94], section_title: 'Table 6.1-2', chunk_type: 'table', text: 'Table 6.1-2 data' }),
    makeSource({ page_numbers: [17], section_title: 'FLM Consultation' }),
    makeSource({ page_numbers: [4, 5], section_title: 'Introduction' }),
    makeSource({ page_numbers: [376, 377], section_title: 'TSD for CSP No. 0235-01-C' }),
    makeSource({ page_numbers: [539, 540], section_title: 'Establish a Reasonable Cost Threshold' }),
    makeSource({ page_numbers: [113], section_title: 'Figure', chunk_type: 'figure_description', text: 'A figure' }),
    makeSource({ page_numbers: [384], section_title: 'TSD for CSP No. 0235-01-C' }),
  ]

  it('resolves bare "p. X · Section…" with truncation marker', () => {
    const input = 'The analysis in p. 17 · FLM Consultation - Comments Receive… confirms the results.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-2)')
    // Section text consumed — no orphaned section text after the badge closing paren
    expect(result).not.toMatch(/\]\(#source-2\)\s*·/)
    expect(result).toContain('confirms the results.')
  })

  it('resolves bare "p. X · Section" with title-case section', () => {
    const input = 'p. 94 · Table 6.1-2 identifies the following measures.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-1)')
    // Bare "· Table" should be consumed, but "p. 94" appears inside the badge label — that's OK
    expect(result).not.toContain(' · Table 6.1-2 identifies')
    // Prose continuation should be preserved
    expect(result).toContain('identifies the following measures.')
  })

  it('resolves bare "p. X–Y" page range', () => {
    const input = 'p. 4–5 states the ultimate control requirement.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-3)')
    // No bare "p. 4–5" outside of badge brackets
    expect(result).toMatch(/\[p\. 4–5[^\]]*\]\(#source-3\)/)
    expect(result).toContain('states the ultimate control requirement.')
  })

  it('resolves bare "p. X · Long Section Title" with title particles', () => {
    const input = 'p. 539–540 · Establish a Reasonable Cost Thresho… addresses this factor.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-5)')
    // Truncated section text consumed — no orphaned "· ..." after badge
    expect(result).not.toMatch(/\]\(#source-5\)\s*·/)
    expect(result).toContain('addresses this factor.')
  })

  it('resolves bare "p. X · Figure" short section', () => {
    const input = 'p. 113 · Figure specifies the resulting emissions limit.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-6)')
    // Section "Figure" should be consumed — no orphaned "· Figure"
    expect(result).not.toContain(' · Figure specifies')
    expect(result).toContain('specifies the resulting emissions limit.')
  })

  it('resolves bare "p. X" without section suffix', () => {
    const input = 'See p. 384 for details on the fuel switch.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-7)')
    // Badge is present and wraps the page reference
    expect(result).toMatch(/\[p\. 384[^\]]*\]\(#source-7\)/)
  })

  it('does not match p. X inside existing [label](#source-N) links', () => {
    const input = '[p. 94 · Table 6.1-2](#source-1) and [p. 113 · Figure](#source-6)'
    const result = preprocessAnswer(input, sources)
    // Should preserve existing links without double-wrapping
    const linkCount = (result.match(/\(#source-\d+\)/g) ?? []).length
    expect(linkCount).toBe(2)
  })

  it('skips unresolvable page numbers (not in allSources)', () => {
    const input = 'See p. 999 for more information.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('p. 999')
    expect(result).not.toContain('#source-')
  })

  it('handles multiple bare citations in one paragraph', () => {
    const input = 'p. 94 · Table 6.1-2 shows the data. Also, p. 113 · Figure specifies the limit.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-1)')
    expect(result).toContain('](#source-6)')
  })

  it('resolves bare "p. X · Section" matching source section_title exactly', () => {
    const input = 'p. 376–377 · TSD for CSP No. 0235-01-C explains the reasoning.'
    const result = preprocessAnswer(input, sources)
    expect(result).toContain('](#source-4)')
    // Section text consumed — no orphaned "· ..." after badge
    expect(result).not.toMatch(/\]\(#source-4\)\s*·/)
    expect(result).toContain('explains the reasoning.')
  })

  it('full production example with mixed citation formats', () => {
    const input = [
      'Yes, a Four-Factor Analysis was conducted. [p. 376–377 · TSD for CSP No. 0235-01-C] [p. 376–377 · TSD for CSP No. 0235-01-C]](#source-4) states that...',
      'p. 94 · Table 6.1-2 identifies the following measures analyzed:',
      'p. 17 · FLM Consultation - Comments Receive… confirms that the analysis was reviewed.',
      'p. 4–5 states the ultimate control requirement.',
      'p. 539–540 · Establish a Reasonable Cost Thresho… addresses this factor.',
      'p. 113 · Figure specifies the resulting emissions limit.',
    ].join('\n')
    const result = preprocessAnswer(input, sources)

    // Should have badges for all citations
    expect(result).toContain('](#source-4)') // duplicated bracket resolved
    expect(result).toContain('](#source-1)') // Table 6.1-2
    expect(result).toContain('](#source-2)') // FLM Consultation
    expect(result).toContain('](#source-3)') // p. 4–5
    expect(result).toContain('](#source-5)') // Cost Threshold
    expect(result).toContain('](#source-6)') // Figure
  })
})
