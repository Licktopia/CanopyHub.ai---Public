"""
Citation metadata extraction — Bluebook legal citation support.

Uses Haiku to classify a document's type (Federal Register notice, CFR section,
state SIP, technical report) and extract the fields needed for Bluebook-formatted
legal citations. Runs on the first 3 pages of a PDF at ingestion time.

Cost: one Haiku call per document (~$0.001–$0.002). Negligible compared to
entity extraction (~$0.20 per 800-chunk doc) or figure extraction.

For Federal Register documents, also detects the "anchor page" — the PDF page
that corresponds to the printed FR start_page number. This offset allows
pinpoint citations: fr_page = start_page + (pdf_page - anchor_page).
"""

import json
import logging
import random
import time
from datetime import date
from typing import Any

import litellm

from shared.config import settings
from shared.cost import cost_tracker
from shared.cost.tracker import CALL_TYPE_CITATION_EXTRACTION
from shared.models.schemas import (
    CFRCitation,
    CitationMetadata,
    CitationType,
    FederalRegisterCitation,
    ReportCitation,
    StateSIPCitation,
)

logger = logging.getLogger(__name__)

# Retry settings — same as entity_extractor.py.
_MAX_RETRIES = 3
_RETRY_BASE_DELAY = 5.0

_SYSTEM_PROMPT = """\
You are extracting legal citation metadata from a document's first pages.
Classify the document type and extract the fields needed for a Bluebook citation.

Document types:

1. **federal_register** — Federal Register notices.
   Look for "Federal Register / Vol. XX, No. YY" header, page numbers in margins
   (e.g., 36654), and publication date. Extract:
   - volume (integer from the header, e.g., 88)
   - start_page (first page number printed in the FR margin)
   - end_page (last page number if visible, otherwise null)
   - date (publication date, ISO format YYYY-MM-DD)
   - title (the rule/notice title as printed)
   - anchor_pdf_page (which PDF page number, 1-indexed, shows the start_page)

2. **cfr** — Code of Federal Regulations sections.
   Look for "Title XX" and part/section references. Extract:
   - title_number (e.g., 40)
   - part (e.g., "51")
   - section (e.g., "308(d)(2)" — include subsection notation if present)
   - year (publication year)

3. **state_sip** — State Implementation Plans.
   Look for a state agency letterhead, title page, or cover page. Extract:
   - state (full state name, e.g., "Hawaii")
   - agency (issuing agency, e.g., "Department of Health")
   - title (document title as printed)
   - date (document date, ISO format YYYY-MM-DD)
   - fr_approval_cite (Federal Register approval citation if mentioned, otherwise null)

4. **report** — Technical reports, EPA guidance, response to comments, TSD.
   Extract:
   - author (agency or organization name, e.g., "U.S. EPA")
   - title (document title)
   - date (document date, ISO format YYYY-MM-DD)
   - url (if a URL is printed on the cover/title page, otherwise null)

If you cannot confidently classify the document, use type "unknown" with no fields.

Respond with a single JSON object (no markdown fencing):
{
  "citation_type": "<type>",
  "fields": { ... type-specific fields ... }
}
"""


class CitationExtractor:
    """
    Extracts Bluebook citation metadata from a document's first pages using Haiku.

    Usage:
        extractor = CitationExtractor()
        metadata = extractor.extract(first_pages_text, document_name)
    """

    def __init__(self, model: str | None = None) -> None:
        self._model = model or settings.model_light

    def extract(
        self,
        first_pages_text: str,
        document_name: str,
        langfuse_parent: Any = None,
    ) -> CitationMetadata | None:
        """
        Classify document type and extract citation fields.

        Args:
            first_pages_text: Concatenated text from the first 3 PDF pages.
            document_name:    Human-readable name (for logging).
            langfuse_parent:  Optional Langfuse observation for tracing.

        Returns:
            CitationMetadata if extraction succeeds, None if the LLM call fails
            or the document cannot be classified.
        """
        if not first_pages_text.strip():
            logger.warning("CitationExtractor: empty text for %s, skipping", document_name)
            return None

        messages = [
            {
                "role": "system",
                "content": _SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": (
                    f"Document name: {document_name}\n\n"
                    f"--- First pages text ---\n{first_pages_text[:8000]}"
                ),
            },
        ]

        generation = None
        if langfuse_parent:
            generation = langfuse_parent.start_observation(
                as_type="generation",
                name="citation_extraction",
                model=self._model,
                input=messages,
            )

        response = None
        for attempt in range(_MAX_RETRIES):
            try:
                response = litellm.completion(model=self._model, messages=messages)
                break
            except litellm.RateLimitError:
                if attempt == _MAX_RETRIES - 1:
                    logger.error(
                        "CitationExtractor: rate limit exhausted for %s", document_name
                    )
                    if generation:
                        generation.update(output="rate_limit_exhausted", level="ERROR").end()
                    return None
                delay = _RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 2)
                logger.warning(
                    "CitationExtractor: rate limit (attempt %d/%d), retrying in %.1fs",
                    attempt + 1, _MAX_RETRIES, delay,
                )
                time.sleep(delay)
            except Exception:
                logger.exception("CitationExtractor: LLM call failed for %s", document_name)
                if generation:
                    generation.update(output="llm_error", level="ERROR").end()
                return None

        if response is None:
            return None

        if response.usage:
            cost_tracker.record(
                response.usage,
                model=self._model,
                call_type=CALL_TYPE_CITATION_EXTRACTION,
            )

        content: str = response.choices[0].message.content or ""

        if generation:
            generation.update(output=content).end()

        return self._parse_response(content, document_name)

    def _parse_response(self, content: str, document_name: str) -> CitationMetadata | None:
        """Parse the LLM JSON response into a CitationMetadata model."""
        # Strip markdown fencing if present
        text = content.strip()
        if text.startswith("```"):
            lines = text.split("\n")
            # Remove first and last lines (fences)
            lines = [l for l in lines if not l.strip().startswith("```")]
            text = "\n".join(lines)

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            logger.warning(
                "CitationExtractor: invalid JSON for %s: %s", document_name, text[:200]
            )
            return None

        citation_type_str = data.get("citation_type", "unknown")
        try:
            citation_type = CitationType(citation_type_str)
        except ValueError:
            logger.warning(
                "CitationExtractor: unknown citation_type %r for %s",
                citation_type_str, document_name,
            )
            return CitationMetadata(citation_type=CitationType.UNKNOWN)

        fields = data.get("fields", {})

        if citation_type == CitationType.FEDERAL_REGISTER:
            return self._parse_federal_register(fields, document_name)
        elif citation_type == CitationType.CFR:
            return self._parse_cfr(fields, document_name)
        elif citation_type == CitationType.STATE_SIP:
            return self._parse_state_sip(fields, document_name)
        elif citation_type == CitationType.REPORT:
            return self._parse_report(fields, document_name)
        else:
            return CitationMetadata(citation_type=CitationType.UNKNOWN)

    def _parse_federal_register(
        self, fields: dict, document_name: str
    ) -> CitationMetadata:
        """Build CitationMetadata for a Federal Register document."""
        try:
            volume_raw = fields.get("volume")
            start_page_raw = fields.get("start_page")
            if volume_raw is None or start_page_raw is None:
                logger.warning(
                    "CitationExtractor: FR doc %s missing volume or start_page", document_name
                )
                return CitationMetadata(citation_type=CitationType.UNKNOWN)

            anchor_pdf_page = fields.get("anchor_pdf_page")
            start_page = int(start_page_raw)
            fr_page_offset: int | None = None
            if anchor_pdf_page is not None:
                fr_page_offset = start_page - int(anchor_pdf_page)

            citation = FederalRegisterCitation(
                volume=int(volume_raw),
                start_page=start_page,
                end_page=int(fields["end_page"]) if fields.get("end_page") else None,
                date=_parse_date(fields["date"]),
                title=fields["title"],
                fr_page_offset=fr_page_offset,
            )
            return CitationMetadata(
                citation_type=CitationType.FEDERAL_REGISTER,
                federal_register=citation,
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(
                "CitationExtractor: failed to parse FR fields for %s: %s", document_name, e
            )
            return CitationMetadata(citation_type=CitationType.UNKNOWN)

    def _parse_cfr(self, fields: dict, document_name: str) -> CitationMetadata:
        """Build CitationMetadata for a CFR document."""
        try:
            citation = CFRCitation(
                title_number=int(fields["title_number"]),
                part=str(fields["part"]),
                section=fields.get("section"),
                year=int(fields["year"]),
            )
            return CitationMetadata(
                citation_type=CitationType.CFR,
                cfr=citation,
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(
                "CitationExtractor: failed to parse CFR fields for %s: %s", document_name, e
            )
            return CitationMetadata(citation_type=CitationType.UNKNOWN)

    def _parse_state_sip(self, fields: dict, document_name: str) -> CitationMetadata:
        """Build CitationMetadata for a state SIP document."""
        try:
            citation = StateSIPCitation(
                state=fields["state"],
                agency=fields["agency"],
                title=fields["title"],
                date=_parse_date(fields["date"]),
                fr_approval_cite=fields.get("fr_approval_cite"),
            )
            return CitationMetadata(
                citation_type=CitationType.STATE_SIP,
                state_sip=citation,
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(
                "CitationExtractor: failed to parse state SIP fields for %s: %s",
                document_name, e,
            )
            return CitationMetadata(citation_type=CitationType.UNKNOWN)

    def _parse_report(self, fields: dict, document_name: str) -> CitationMetadata:
        """Build CitationMetadata for a technical report."""
        try:
            citation = ReportCitation(
                author=fields["author"],
                title=fields["title"],
                date=_parse_date(fields["date"]),
                url=fields.get("url"),
            )
            return CitationMetadata(
                citation_type=CitationType.REPORT,
                report=citation,
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(
                "CitationExtractor: failed to parse report fields for %s: %s",
                document_name, e,
            )
            return CitationMetadata(citation_type=CitationType.UNKNOWN)


def _parse_date(value: str) -> date:
    """
    Parse a date string into a date object.

    Accepts ISO format (YYYY-MM-DD) and common LLM output formats like
    "June 5, 2023", "January 2023", "2023". Falls back to best-effort
    parsing so Haiku's varied date formats don't cause extraction failures.
    """
    if not value or not isinstance(value, str):
        raise ValueError(f"Cannot parse date: {value!r}")

    value = value.strip()

    # ISO format: 2023-06-05
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass

    # "June 5, 2023" or "January 15, 2023"
    from datetime import datetime
    for fmt in ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue

    # "June 2023" or "Jan 2023" — day defaults to 1
    for fmt in ("%B %Y", "%b %Y", "%b. %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue

    # "2023" — year only
    if value.isdigit() and len(value) == 4:
        return date(int(value), 1, 1)

    raise ValueError(f"Cannot parse date: {value!r}")
