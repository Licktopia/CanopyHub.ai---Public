/**
 * Deterministic Bluebook citation formatting from CitationMetadata.
 *
 * Templates follow standard Bluebook conventions for the document types
 * common in SIP/environmental law practice. The lawyer should review
 * before pasting into a brief — these are helpers, not authoritative.
 */
import type { CitationMetadata, SourceChunk } from '@/types/api'

/** Format a number with comma separators: 36654 → "36,654". */
function fmtNum(n: number): string {
  return n.toLocaleString('en-US')
}

/** Format ISO date as Bluebook style: "2023-06-05" → "June 5, 2023". */
function fmtDate(iso: string): string {
  const d = new Date(iso + 'T00:00:00')
  return d.toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' })
}

/** Format ISO date as short month + year: "2023-01-15" → "Jan. 2023". */
function fmtShortDate(iso: string): string {
  const d = new Date(iso + 'T00:00:00')
  const month = d.toLocaleDateString('en-US', { month: 'short' })
  return `${month} ${d.getFullYear()}`
}

/**
 * Compute a pinpoint page number for a source chunk.
 *
 * For Federal Register docs: uses fr_page_offset to map PDF page → FR page.
 * For other types: uses generic page_offset, or falls back to doc_page_numbers,
 * or finally raw PDF page number.
 */
function getPinpointPage(source: SourceChunk, meta: CitationMetadata): string | null {
  const pdfPage = source.page_numbers[0]
  if (!pdfPage) return null

  // FR: precise offset from anchor page detection
  if (meta.citation_type === 'federal_register' && meta.federal_register?.fr_page_offset != null) {
    return fmtNum(meta.federal_register.fr_page_offset + pdfPage)
  }

  // Generic offset: printed = pdf_page - page_offset
  if (meta.page_offset != null) {
    const printed = pdfPage - meta.page_offset
    if (printed > 0) return String(printed)
  }

  // Fall back to doc_page_numbers from the chunk itself
  if (source.doc_page_numbers?.length) {
    return source.doc_page_numbers[0]
  }

  // Last resort: PDF page
  return `PDF p. ${pdfPage}`
}

/**
 * Format a Bluebook citation for a source chunk.
 *
 * Returns the formatted string, or a simple fallback if no citation metadata exists.
 */
export function formatBluebookCitation(source: SourceChunk): string {
  const meta = source.citation_metadata
  if (!meta || meta.citation_type === 'unknown') {
    // Fallback: Document Name, p. X
    const page = source.doc_page_numbers?.[0] ?? String(source.page_numbers[0])
    return `${source.document_name}, at ${page}`
  }

  switch (meta.citation_type) {
    case 'federal_register': {
      const fr = meta.federal_register
      if (!fr) break
      // FR pinpoint only from fr_page_offset — generic fallbacks don't apply
      let pinpointStr = ''
      if (fr.fr_page_offset != null && source.page_numbers[0]) {
        const computed = fr.fr_page_offset + source.page_numbers[0]
        if (computed !== fr.start_page) {
          pinpointStr = `, ${fmtNum(computed)}`
        }
      }
      return `${fr.volume} Fed. Reg. ${fmtNum(fr.start_page)}${pinpointStr} (${fmtDate(fr.date)})`
    }

    case 'cfr': {
      const cfr = meta.cfr
      if (!cfr) break
      const section = cfr.section ? `.${cfr.section}` : ''
      return `${cfr.title_number} C.F.R. § ${cfr.part}${section} (${cfr.year})`
    }

    case 'state_sip': {
      const sip = meta.state_sip
      if (!sip) break
      const pinpoint = getPinpointPage(source, meta)
      const atPage = pinpoint ? `, at ${pinpoint}` : ''
      return `${sip.agency}, ${sip.title}${atPage} (${fmtShortDate(sip.date)})`
    }

    case 'report': {
      const rpt = meta.report
      if (!rpt) break
      const pinpoint = getPinpointPage(source, meta)
      const atPage = pinpoint ? `, at ${pinpoint}` : ''
      return `${rpt.author}, ${rpt.title}${atPage} (${fmtShortDate(rpt.date)})`
    }
  }

  // If type-specific data was missing, fall back
  const page = source.doc_page_numbers?.[0] ?? String(source.page_numbers[0])
  return `${source.document_name}, at ${page}`
}
