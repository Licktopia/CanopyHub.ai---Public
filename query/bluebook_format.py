"""
Deterministic Bluebook citation formatting from CitationMetadata.

Used by the export pipeline (PDF/DOCX) to render properly formatted legal
citations in the Sources block. Mirrors the frontend bluebookFormat.ts logic
so citations are consistent across copy-to-clipboard and exported documents.

The lawyer should review before submitting — these are helpers, not authoritative.
"""

from datetime import date

from shared.models.schemas import CitationMetadata, CitationType


def _fmt_num(n: int) -> str:
    """Format a number with comma separators: 36654 → '36,654'."""
    return f"{n:,}"


def _fmt_date(d: date) -> str:
    """Format date as Bluebook style: June 5, 2023."""
    # %#d is Windows no-padding; %-d is Unix. Use explicit formatting to be safe.
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _fmt_short_date(d: date) -> str:
    """Format date as short month + year: Jan. 2023."""
    month = d.strftime("%b")
    return f"{month}. {d.year}" if hasattr(d, "strftime") else str(d)


def _get_pinpoint_page(
    page_numbers: list[int],
    doc_page_numbers: list[str] | None,
    meta: CitationMetadata,
) -> str | None:
    """
    Compute a pinpoint page for a source.

    Priority: FR offset → generic offset → doc_page_numbers → PDF page.
    """
    pdf_page = page_numbers[0] if page_numbers else None
    if pdf_page is None:
        return None

    # FR: precise offset
    if (
        meta.citation_type == CitationType.FEDERAL_REGISTER
        and meta.federal_register
        and meta.federal_register.fr_page_offset is not None
    ):
        return _fmt_num(meta.federal_register.fr_page_offset + pdf_page)

    # Generic offset
    if meta.page_offset is not None:
        printed = pdf_page - meta.page_offset
        if printed > 0:
            return str(printed)

    # Fall back to doc_page_numbers
    if doc_page_numbers:
        return doc_page_numbers[0]

    # Last resort
    return f"PDF p. {pdf_page}"


def format_bluebook_citation(
    document_name: str,
    page_numbers: list[int],
    doc_page_numbers: list[str] | None,
    citation_metadata: CitationMetadata | None,
) -> str:
    """
    Format a Bluebook citation for a source.

    Args:
        document_name:     Human-readable document name (fallback).
        page_numbers:      PDF page numbers from the chunk.
        doc_page_numbers:  Printed page numbers from the chunk.
        citation_metadata: CitationMetadata from the documents table.

    Returns:
        Formatted citation string.
    """
    if not citation_metadata or citation_metadata.citation_type == CitationType.UNKNOWN:
        page = (doc_page_numbers[0] if doc_page_numbers else str(page_numbers[0]) if page_numbers else "")
        return f"{document_name}, at {page}" if page else document_name

    meta = citation_metadata

    if meta.citation_type == CitationType.FEDERAL_REGISTER and meta.federal_register:
        fr = meta.federal_register
        # FR pinpoint only from fr_page_offset — generic fallbacks don't apply
        pinpoint: str | None = None
        if fr.fr_page_offset is not None and page_numbers:
            computed = fr.fr_page_offset + page_numbers[0]
            if computed != fr.start_page:
                pinpoint = _fmt_num(computed)
        pinpoint_str = f", {pinpoint}" if pinpoint else ""
        return f"{fr.volume} Fed. Reg. {_fmt_num(fr.start_page)}{pinpoint_str} ({_fmt_date(fr.date)})"

    if meta.citation_type == CitationType.CFR and meta.cfr:
        cfr = meta.cfr
        section = f".{cfr.section}" if cfr.section else ""
        return f"{cfr.title_number} C.F.R. § {cfr.part}{section} ({cfr.year})"

    if meta.citation_type == CitationType.STATE_SIP and meta.state_sip:
        sip = meta.state_sip
        pinpoint = _get_pinpoint_page(page_numbers, doc_page_numbers, meta)
        at_page = f", at {pinpoint}" if pinpoint else ""
        return f"{sip.agency}, {sip.title}{at_page} ({_fmt_short_date(sip.date)})"

    if meta.citation_type == CitationType.REPORT and meta.report:
        rpt = meta.report
        pinpoint = _get_pinpoint_page(page_numbers, doc_page_numbers, meta)
        at_page = f", at {pinpoint}" if pinpoint else ""
        return f"{rpt.author}, {rpt.title}{at_page} ({_fmt_short_date(rpt.date)})"

    # Type-specific data missing — fall back
    page = (doc_page_numbers[0] if doc_page_numbers else str(page_numbers[0]) if page_numbers else "")
    return f"{document_name}, at {page}" if page else document_name
