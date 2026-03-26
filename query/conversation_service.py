"""
Conversation service.

Handles all persistence for multi-conversation threads:
  - CRUD for conversations and their message turns
  - Haiku-powered title generation (called after the first turn completes)
  - Haiku-powered on-demand summary generation
  - Export (PDF via weasyprint, DOCX via python-docx, JSON)

Architecture:
  This is the service layer — all business logic lives here.
  The API router (query/api/conversations_api.py) is a thin wrapper that
  calls these methods and translates to HTTP responses.
  All DB access uses psycopg2 directly (no ORM), consistent with the rest
  of the query service.

Per-user conversation limit:
  CONVERSATION_LIMIT = 25. Enforced at create time — the API returns 409
  when the limit is reached, and the frontend shows the limit-reached modal.
"""

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import markdown as md_lib

import psycopg2
import psycopg2.extras

from shared.config import settings
from shared.models.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationImport,
    ConversationListResponse,
    ConversationMessage,
    ConversationMessageCreate,
    ConversationMessageUpdate,
    ConversationSummary,
    ConversationSummaryResponse,
)

logger = logging.getLogger(__name__)

CONVERSATION_LIMIT = 25

# Path to the Haiku summary prompt template.
_SUMMARY_PROMPT_PATH = Path(__file__).parent / "runtime_prompts" / "conversation_summary.txt"


class ConversationService:
    """
    Manages conversation persistence for the query service.

    Instantiated once at startup and stored on app.state, following the same
    pattern as AgentService. The llm_client is used only for title and summary
    generation — not for answering queries.
    """

    def __init__(self, dsn: str, llm_client: Any) -> None:
        """
        Args:
            dsn:        PostgreSQL connection string (settings.database_url).
            llm_client: LiteLLMClient instance for title / summary generation.
        """
        self._dsn = dsn
        self._llm = llm_client

    # ── Private helpers ────────────────────────────────────────────────────────

    def _connect(self) -> psycopg2.extensions.connection:
        """Open a new psycopg2 connection. Caller must close it."""
        conn = psycopg2.connect(self._dsn)
        psycopg2.extras.register_uuid(conn)
        return conn

    @staticmethod
    def _row_to_summary(row: dict) -> ConversationSummary:
        superseded_at = row.get("bundle_superseded_at")
        bundle_expires_at: str | None = None
        if superseded_at is not None:
            expires = superseded_at + timedelta(days=settings.bundle_retention_days)
            bundle_expires_at = expires.isoformat()
        return ConversationSummary(
            conversation_id=str(row["conversation_id"]),
            title=row["title"],
            message_count=row["message_count"],
            last_message_at=row["last_message_at"].isoformat() if row["last_message_at"] else None,
            bundle_id=row["bundle_id"],
            bundle_title=row.get("bundle_title"),
            program=row["program"],
            summary=row["summary"],
            summary_generated_at=(
                row["summary_generated_at"].isoformat() if row["summary_generated_at"] else None
            ),
            created_at=row["created_at"].isoformat(),
            bundle_superseded_at=superseded_at.isoformat() if superseded_at else None,
            bundle_expires_at=bundle_expires_at,
        )

    @staticmethod
    def _row_to_message(row: dict) -> ConversationMessage:
        return ConversationMessage(
            message_id=str(row["message_id"]),
            conversation_id=str(row["conversation_id"]),
            turn_index=row["turn_index"],
            query=row["query"],
            answer=row["answer"],
            sources=row["sources"],
            all_sources=row.get("all_sources"),
            tool_steps=row["tool_steps"],
            usage=row["usage"],
            quality_tier=row["quality_tier"],
            model=row["model"],
            is_agent_mode=row["is_agent_mode"],
            warning=row["warning"],
            created_at=row["created_at"].isoformat(),
        )

    # ── CRUD ───────────────────────────────────────────────────────────────────

    def create_conversation(
        self,
        user_id: str,
        account_id: str,
        payload: ConversationCreate,
    ) -> str:
        """
        Create a new conversation and return its conversation_id.

        Raises ValueError if the user has reached CONVERSATION_LIMIT.
        The conversation is created with a placeholder title (first 60 chars of
        the first query). The Haiku-generated title is written separately after
        the first turn via generate_title().
        """
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Enforce per-user limit.
                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM conversations WHERE user_id = %s",
                    (user_id,),
                )
                row = cur.fetchone()
                if row["cnt"] >= CONVERSATION_LIMIT:
                    raise ValueError(
                        f"Conversation limit of {CONVERSATION_LIMIT} reached. "
                        "Delete or export a conversation to create a new one."
                    )

                cur.execute(
                    """
                    INSERT INTO conversations
                        (user_id, account_id, title, bundle_id, program, document_ids)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING conversation_id
                    """,
                    (
                        user_id,
                        account_id,
                        payload.title,
                        payload.bundle_id or payload.parent_bundle_id,
                        payload.program,
                        payload.document_ids or None,
                    ),
                )
                conversation_id = str(cur.fetchone()["conversation_id"])
            conn.commit()
            logger.info("Created conversation %s for user %s", conversation_id, user_id)
            return conversation_id
        finally:
            conn.close()

    def list_conversations(self, user_id: str) -> ConversationListResponse:
        """
        Return all conversations for a user, sorted most-recent-first.

        Joins bundles to include bundle_title for sidebar display.
        Always includes the per-user limit so the frontend knows when to
        show the limit-reached flow.
        """
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT
                        c.conversation_id,
                        c.title,
                        c.message_count,
                        c.last_message_at,
                        c.bundle_id,
                        b.title          AS bundle_title,
                        b.superseded_at  AS bundle_superseded_at,
                        c.program,
                        c.summary,
                        c.summary_generated_at,
                        c.created_at
                    FROM conversations c
                    LEFT JOIN bundles b ON b.bundle_id = c.bundle_id
                    WHERE c.user_id = %s
                    ORDER BY c.last_message_at DESC NULLS LAST, c.created_at DESC
                    """,
                    (user_id,),
                )
                rows = cur.fetchall()
        finally:
            conn.close()

        conversations = [self._row_to_summary(dict(r)) for r in rows]
        return ConversationListResponse(
            conversations=conversations,
            total=len(conversations),
            limit=CONVERSATION_LIMIT,
        )

    def get_conversation(self, conversation_id: str, user_id: str) -> ConversationDetail | None:
        """
        Return a conversation with all messages, or None if not found / not owned by user.

        Messages are returned in turn_index order (ascending).
        """
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Fetch conversation header (scoped to user for auth).
                cur.execute(
                    """
                    SELECT
                        c.conversation_id,
                        c.title,
                        c.message_count,
                        c.bundle_id,
                        c.document_ids,
                        b.title          AS bundle_title,
                        b.superseded_at  AS bundle_superseded_at,
                        c.program,
                        c.summary,
                        c.summary_generated_at,
                        c.created_at,
                        c.updated_at,
                        c.last_message_at
                    FROM conversations c
                    LEFT JOIN bundles b ON b.bundle_id = c.bundle_id
                    WHERE c.conversation_id = %s AND c.user_id = %s
                    """,
                    (conversation_id, user_id),
                )
                conv_row = cur.fetchone()
                if conv_row is None:
                    return None

                # Fetch all message turns in order.
                cur.execute(
                    """
                    SELECT *
                    FROM conversation_messages
                    WHERE conversation_id = %s
                    ORDER BY turn_index ASC
                    """,
                    (conversation_id,),
                )
                message_rows = cur.fetchall()
        finally:
            conn.close()

        r = dict(conv_row)
        superseded_at = r.get("bundle_superseded_at")
        bundle_expires_at: str | None = None
        if superseded_at is not None:
            expires = superseded_at + timedelta(days=settings.bundle_retention_days)
            bundle_expires_at = expires.isoformat()
        return ConversationDetail(
            conversation_id=str(r["conversation_id"]),
            title=r["title"],
            message_count=r["message_count"],
            bundle_id=r["bundle_id"],
            bundle_title=r.get("bundle_title"),
            program=r["program"],
            summary=r["summary"],
            summary_generated_at=(
                r["summary_generated_at"].isoformat() if r["summary_generated_at"] else None
            ),
            created_at=r["created_at"].isoformat(),
            updated_at=r["updated_at"].isoformat(),
            last_message_at=r["last_message_at"].isoformat() if r["last_message_at"] else None,
            document_ids=list(r["document_ids"]) if r.get("document_ids") else None,
            bundle_superseded_at=superseded_at.isoformat() if superseded_at else None,
            bundle_expires_at=bundle_expires_at,
            messages=[self._row_to_message(dict(m)) for m in message_rows],
        )

    def update_title(self, conversation_id: str, user_id: str, title: str) -> bool:
        """
        Rename a conversation. Returns False if not found / not owned by user.
        """
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE conversations
                    SET title = %s, updated_at = now()
                    WHERE conversation_id = %s AND user_id = %s
                    """,
                    (title, conversation_id, user_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        finally:
            conn.close()
        return updated

    def update_scope(
        self,
        conversation_id: str,
        user_id: str,
        document_ids: list[str] | None,
    ) -> bool:
        """
        Update the active document subset for a conversation.

        Implements rule 3 of the scope-tracking contract: document_ids are kept
        current in the DB throughout the conversation so that the archived-bundle
        banner and scope restoration both work correctly after page reload.

        document_ids=None resets to full-bundle scope (all documents).
        Returns False if the conversation is not found or not owned by user.
        """
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE conversations
                    SET document_ids = %s, updated_at = now()
                    WHERE conversation_id = %s AND user_id = %s
                    """,
                    (document_ids or None, conversation_id, user_id),
                )
                updated = cur.rowcount > 0
            conn.commit()
        finally:
            conn.close()
        return updated

    def delete_conversation(self, conversation_id: str, user_id: str) -> bool:
        """
        Delete a conversation and all its messages (CASCADE).
        Returns False if not found / not owned by user.
        """
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM conversations WHERE conversation_id = %s AND user_id = %s",
                    (conversation_id, user_id),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        finally:
            conn.close()
        if deleted:
            logger.info("Deleted conversation %s", conversation_id)
        return deleted

    # ── Messages ───────────────────────────────────────────────────────────────

    def append_message(
        self,
        conversation_id: str,
        user_id: str,
        payload: ConversationMessageCreate,
    ) -> ConversationMessage:
        """
        Append a completed Q&A turn to a conversation.

        turn_index is assigned as the current message_count (0-based), then
        message_count and last_message_at are updated atomically in the same
        transaction.

        Returns the saved ConversationMessage.
        """
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Verify ownership and get current message_count.
                # FOR UPDATE locks the conversations row so that two concurrent
                # append_message calls for the same conversation read different
                # message_count values (the second waits for the first to commit).
                # Without this, rapid back-to-back turns read the same count,
                # both attempt INSERT with the same turn_index, and the UNIQUE
                # constraint (conversation_id, turn_index) silently drops one.
                cur.execute(
                    "SELECT message_count FROM conversations WHERE conversation_id = %s AND user_id = %s FOR UPDATE",
                    (conversation_id, user_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError(f"Conversation {conversation_id} not found")
                turn_index = row["message_count"]

                cur.execute(
                    """
                    INSERT INTO conversation_messages
                        (conversation_id, turn_index, query, answer, sources, all_sources,
                         tool_steps, usage, quality_tier, model, is_agent_mode, warning)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        conversation_id,
                        turn_index,
                        payload.query,
                        payload.answer,
                        json.dumps(payload.sources) if payload.sources else None,
                        json.dumps(payload.all_sources) if payload.all_sources else None,
                        json.dumps(payload.tool_steps) if payload.tool_steps else None,
                        json.dumps(payload.usage) if payload.usage else None,
                        payload.quality_tier,
                        payload.model,
                        payload.is_agent_mode,
                        payload.warning,
                    ),
                )
                msg_row = dict(cur.fetchone())

                # Update conversation metadata.
                cur.execute(
                    """
                    UPDATE conversations
                    SET message_count = message_count + 1,
                        last_message_at = now(),
                        updated_at = now()
                    WHERE conversation_id = %s
                    """,
                    (conversation_id,),
                )
            conn.commit()
        finally:
            conn.close()

        return self._row_to_message(msg_row)

    def update_message(
        self,
        conversation_id: str,
        message_id: str,
        user_id: str,
        payload: ConversationMessageUpdate,
    ) -> ConversationMessage:
        """
        Update an existing message turn (e.g. after a continuation round
        appends new research to the same logical turn).

        Only fields present in the payload are overwritten; None fields are
        left unchanged.  Ownership is verified via the conversations table.
        """
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Verify ownership.
                cur.execute(
                    "SELECT 1 FROM conversations WHERE conversation_id = %s AND user_id = %s",
                    (conversation_id, user_id),
                )
                if cur.fetchone() is None:
                    raise ValueError(f"Conversation {conversation_id} not found")

                # Build SET clause from non-None fields.
                fields: list[str] = []
                values: list[Any] = []
                for col in (
                    "answer", "sources", "all_sources", "tool_steps",
                    "usage", "quality_tier", "model", "warning",
                ):
                    val = getattr(payload, col)
                    if val is None:
                        continue
                    if col in ("sources", "all_sources", "tool_steps", "usage"):
                        fields.append(f"{col} = %s")
                        values.append(json.dumps(val))
                    else:
                        fields.append(f"{col} = %s")
                        values.append(val)

                if not fields:
                    raise ValueError("No fields to update")

                values.extend([conversation_id, message_id])
                cur.execute(
                    f"""
                    UPDATE conversation_messages
                    SET {', '.join(fields)}
                    WHERE conversation_id = %s AND message_id = %s
                    RETURNING *
                    """,
                    values,
                )
                row = cur.fetchone()
                if row is None:
                    raise ValueError(f"Message {message_id} not found")

                # Touch conversation timestamp.
                cur.execute(
                    "UPDATE conversations SET updated_at = now() WHERE conversation_id = %s",
                    (conversation_id,),
                )
            conn.commit()
        finally:
            conn.close()

        return self._row_to_message(dict(row))

    # ── Title generation ───────────────────────────────────────────────────────

    def generate_title(self, conversation_id: str, user_id: str, first_query: str) -> str:
        """
        Generate a concise title for the conversation using Haiku.

        Called once after the first turn completes. Updates conversations.title
        in the DB and returns the generated title.

        Falls back to a truncated version of first_query if the LLM call fails,
        so the sidebar never shows a blank title.
        """
        fallback = _truncate_title(first_query)
        try:
            response = self._llm.chat(
                messages=[
                    {
                        "role": "user",
                        "content": (
                            "Generate a short, descriptive title (6–8 words) for a legal research "
                            "conversation that starts with this question. Return only the title — "
                            "no quotes, no punctuation at the end, no explanation.\n\n"
                            f"Question: {first_query[:500]}"
                        ),
                    }
                ],
                model_tier="light",
                max_tokens=30,
            )
            title = response.content.strip().strip('"').strip("'")
            if not title:
                title = fallback
        except Exception:
            logger.warning(
                "Title generation failed for conversation %s — using fallback",
                conversation_id,
                exc_info=True,
            )
            title = fallback

        # Persist whether we used the LLM title or the fallback.
        self.update_title(conversation_id, user_id, title)
        logger.info("Title set for conversation %s: %r", conversation_id, title)
        return title

    # ── Summary generation ─────────────────────────────────────────────────────

    def generate_summary(self, conversation_id: str, user_id: str) -> ConversationSummaryResponse:
        """
        Generate an AI summary of the conversation using Haiku.

        Fetches all turns, builds a compact transcript, and asks Haiku for a
        3–5 sentence summary covering what was researched, what was found, and
        any key citations.

        Stores the result in conversations.summary and summary_generated_at.
        Raises ValueError if the conversation is not found or has no messages.
        """
        detail = self.get_conversation(conversation_id, user_id)
        if detail is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        if not detail.messages:
            raise ValueError("Cannot summarise a conversation with no messages")

        # Build a compact transcript — query + answer only, no tool steps.
        transcript_parts: list[str] = []
        for msg in detail.messages:
            transcript_parts.append(f"Q: {msg.query}")
            if msg.answer:
                # Truncate very long answers to keep token cost low.
                answer_preview = msg.answer[:2000] if len(msg.answer) > 2000 else msg.answer
                transcript_parts.append(f"A: {answer_preview}")
        transcript = "\n\n".join(transcript_parts)

        # Load the summary prompt template.
        try:
            prompt_template = _SUMMARY_PROMPT_PATH.read_text(encoding="utf-8")
        except OSError:
            prompt_template = (
                "Summarize the topics covered in this conversation in 2–3 sentences. "
                "Name the documents, facilities, or regulatory issues discussed — "
                "do not include specific findings, numbers, page references, or conclusions. "
                "Do NOT start with 'This conversation' or 'This legal research conversation' — "
                "lead with the substance. Stop after 3 sentences.\n\n"
                "Conversation:\n{transcript}"
            )

        prompt = prompt_template.replace("{transcript}", transcript)

        response = self._llm.chat(
            messages=[{"role": "user", "content": prompt}],
            model_tier="light",
            max_tokens=300,
        )
        summary = response.content.strip()
        # Strip any markdown heading the model adds despite the prompt instruction.
        summary = re.sub(r'^#+\s*\S[^\n]*\n+', '', summary).strip()
        generated_at = datetime.now(timezone.utc)

        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE conversations
                    SET summary = %s,
                        summary_generated_at = %s,
                        updated_at = now()
                    WHERE conversation_id = %s AND user_id = %s
                    """,
                    (summary, generated_at, conversation_id, user_id),
                )
            conn.commit()
        finally:
            conn.close()

        logger.info("Summary generated for conversation %s", conversation_id)
        return ConversationSummaryResponse(
            summary=summary,
            summary_generated_at=generated_at.isoformat(),
        )

    def update_summary(self, conversation_id: str, user_id: str, summary: str) -> ConversationSummaryResponse:
        """
        Persist a manually-edited summary for the conversation.

        Does not invoke the LLM — stores the caller-supplied text verbatim.
        Sets summary_generated_at to now() so the staleness indicator resets.
        Raises ValueError if the conversation is not found.
        """
        generated_at = datetime.now(timezone.utc)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE conversations
                    SET summary = %s,
                        summary_generated_at = %s,
                        updated_at = now()
                    WHERE conversation_id = %s AND user_id = %s
                    RETURNING conversation_id
                    """,
                    (summary, generated_at, conversation_id, user_id),
                )
                if cur.fetchone() is None:
                    raise ValueError(f"Conversation {conversation_id} not found")
            conn.commit()
        finally:
            conn.close()

        logger.info("Summary manually updated for conversation %s", conversation_id)
        return ConversationSummaryResponse(
            summary=summary,
            summary_generated_at=generated_at.isoformat(),
        )

    # ── Import ─────────────────────────────────────────────────────────────────

    def import_conversation(
        self,
        user_id: str,
        account_id: str,
        payload: ConversationImport,
    ) -> str:
        """
        Import a conversation from a JSON export.

        Creates a new conversation row with a fresh UUID and inserts each message
        from the export. The original conversation_id is ignored — a new one is
        assigned so imports never collide with existing conversations.

        bundle_id is preserved verbatim; if the bundle was deleted the FK will
        fail unless we set it to NULL. We catch IntegrityError and retry with
        bundle_id=NULL so a missing bundle doesn't block the import.

        Counts against the user's conversation limit (raises ValueError if full).
        """
        conn = self._connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Enforce limit.
                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM conversations WHERE user_id = %s",
                    (user_id,),
                )
                if cur.fetchone()["cnt"] >= CONVERSATION_LIMIT:
                    raise ValueError(
                        f"Conversation limit of {CONVERSATION_LIMIT} reached. "
                        "Delete a conversation before importing."
                    )

                # Create conversation, falling back to null bundle_id on FK miss.
                try:
                    cur.execute(
                        """
                        INSERT INTO conversations
                            (user_id, account_id, title, bundle_id, program, summary)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING conversation_id
                        """,
                        (
                            user_id,
                            account_id,
                            payload.title,
                            payload.bundle_id,
                            payload.program,
                            payload.summary,
                        ),
                    )
                except psycopg2.errors.ForeignKeyViolation:
                    conn.rollback()
                    cur.execute(
                        """
                        INSERT INTO conversations
                            (user_id, account_id, title, bundle_id, program, summary)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING conversation_id
                        """,
                        (user_id, account_id, payload.title, None, payload.program, payload.summary),
                    )
                conversation_id = str(cur.fetchone()["conversation_id"])

                # Insert messages in order.
                for i, msg in enumerate(payload.messages):
                    cur.execute(
                        """
                        INSERT INTO conversation_messages
                            (conversation_id, turn_index, query, answer, sources,
                             quality_tier, model, is_agent_mode)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            conversation_id,
                            i,
                            msg.get("query", ""),
                            msg.get("answer", ""),
                            json.dumps(msg.get("sources") or []),
                            msg.get("quality_tier"),
                            msg.get("model"),
                            msg.get("is_agent_mode", True),
                        ),
                    )

                # Update message_count on the conversation.
                msg_count = len(payload.messages)
                if msg_count > 0:
                    cur.execute(
                        """
                        UPDATE conversations
                        SET message_count = %s,
                            last_message_at = now(),
                            updated_at = now()
                        WHERE conversation_id = %s
                        """,
                        (msg_count, conversation_id),
                    )
            conn.commit()
        finally:
            conn.close()

        logger.info(
            "Imported conversation %s for user %s (%d messages)",
            conversation_id,
            user_id,
            len(payload.messages),
        )
        return conversation_id

    # ── Export ─────────────────────────────────────────────────────────────────

    def export_json(self, conversation_id: str, user_id: str) -> dict:
        """
        Return the full conversation as a JSON-serialisable dict.

        Used for both the JSON download endpoint and as the data source for
        PDF/DOCX rendering.
        """
        detail = self.get_conversation(conversation_id, user_id)
        if detail is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        return detail.model_dump()

    def export_pdf(self, conversation_id: str, user_id: str) -> bytes:
        """
        Render the conversation as a PDF and return the raw bytes.

        Uses weasyprint to convert a Jinja2-rendered HTML template to PDF.
        Citation tags [Excerpt N] are converted to inline (N) references with
        a Sources block after each answer.
        """
        import weasyprint
        from jinja2 import Environment, FileSystemLoader

        detail = self.get_conversation(conversation_id, user_id)
        if detail is None:
            raise ValueError(f"Conversation {conversation_id} not found")

        env = Environment(
            loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
            autoescape=True,
        )
        template = env.get_template("conversation_export.html")
        html = template.render(
            conversation=detail,
            rendered_messages=_render_messages_for_export(detail.messages),
        )
        return weasyprint.HTML(string=html).write_pdf()

    def export_docx(self, conversation_id: str, user_id: str) -> bytes:
        """
        Render the conversation as a DOCX and return the raw bytes.

        Uses python-docx with a lightweight markdown-to-docx pass for
        bold/bullet/heading formatting. [Excerpt N] tags become inline (N)
        citations with a Sources block after each answer.
        """
        import io

        from docx import Document

        detail = self.get_conversation(conversation_id, user_id)
        if detail is None:
            raise ValueError(f"Conversation {conversation_id} not found")

        doc = Document()

        # Cover
        doc.add_heading(detail.title, level=1)
        if detail.bundle_title:
            doc.add_paragraph(f"Bundle: {detail.bundle_title}")
        if detail.messages:
            first_ts = detail.messages[0].created_at[:10]
            last_ts = detail.messages[-1].created_at[:10]
            date_range = first_ts if first_ts == last_ts else f"{first_ts} – {last_ts}"
            doc.add_paragraph(f"Date: {date_range}")

        if detail.summary:
            doc.add_heading("Executive Summary", level=2)
            doc.add_paragraph(detail.summary)

        doc.add_page_break()

        for msg in detail.messages:
            # User question
            doc.add_heading(msg.query, level=2)

            if msg.answer:
                answer_text, inline_sources = _resolve_excerpt_tags(msg.answer, msg.sources or [])
                _add_markdown_paragraphs(doc, answer_text)

                # Inline sources block
                if inline_sources:
                    doc.add_paragraph("Sources:", style="Intense Quote")
                    for num, src in inline_sources.items():
                        p = doc.add_paragraph(style="List Bullet")
                        bluebook = src.get("bluebook_citation")
                        if bluebook:
                            p.add_run(f"({num}) {bluebook}").bold = True
                        else:
                            p.add_run(f"({num}) {src.get('document_name', '')}").bold = True
                            pages = src.get("doc_page_numbers") or src.get("page_numbers") or []
                            if pages:
                                p.add_run(f", p. {', '.join(str(p) for p in pages)}")
                        excerpt = src.get("text", "")
                        if excerpt:
                            p.add_run(f'\n"{excerpt[:300]}"').italic = True

        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()


# ── Module-level helpers ───────────────────────────────────────────────────────

def _truncate_title(text: str, max_chars: int = 60) -> str:
    """Trim text to max_chars at a word boundary."""
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars].rsplit(" ", 1)[0]
    return truncated or text[:max_chars]


def _render_messages_for_export(messages: list[ConversationMessage]) -> list[dict]:
    """
    Pre-process messages for the HTML/PDF template.

    Resolves [Excerpt N] tags to inline (N) citations and builds a per-message
    sources list for rendering below each answer.
    """
    result = []
    for msg in messages:
        # Use all_sources (full retrieval set) to resolve [Excerpt N] numbers —
        # the N values in the answer text are 1-based indices into allSources,
        # not into the filtered cited-only sources list.
        resolver_sources = msg.all_sources or msg.sources or []
        answer_text, inline_sources = _resolve_excerpt_tags(msg.answer or "", resolver_sources)
        answer_html = md_lib.markdown(answer_text, extensions=["nl2br"])
        result.append({
            "query": msg.query,
            "answer": answer_html,
            "inline_sources": inline_sources,
            "created_at": msg.created_at,
        })
    return result



def _resolve_excerpt_tags(answer: str, sources: list[dict]) -> tuple[str, dict[int, dict]]:
    """
    Replace [Excerpt N] tags in the answer text with inline (N) citations.

    When a source has citation_metadata, a pre-formatted Bluebook citation
    string is added under the key 'bluebook_citation' for the export template.

    Returns:
        answer_text:    The answer with [Excerpt N] replaced by (N).
        inline_sources: Dict mapping citation number → source dict for the
                        Sources block rendered after the answer.
    """
    import re

    from query.bluebook_format import format_bluebook_citation
    from shared.models.schemas import CitationMetadata

    inline_sources: dict[int, dict] = {}
    source_map = {i + 1: src for i, src in enumerate(sources)}

    def replacer(m: re.Match) -> str:
        n = int(m.group(1))
        if n in source_map:
            src = source_map[n]
            # Add Bluebook citation if citation_metadata is present
            cite_raw = src.get("citation_metadata")
            if cite_raw and isinstance(cite_raw, dict):
                try:
                    cite_meta = CitationMetadata(**cite_raw)
                    src["bluebook_citation"] = format_bluebook_citation(
                        document_name=src.get("document_name", ""),
                        page_numbers=src.get("page_numbers", []),
                        doc_page_numbers=src.get("doc_page_numbers"),
                        citation_metadata=cite_meta,
                    )
                except Exception:
                    pass  # Fall back to default rendering
            inline_sources[n] = src
        return f"({n})"

    answer_text = re.sub(r"\[Excerpt (\d+)\]", replacer, answer)
    return answer_text, inline_sources


def _add_markdown_paragraphs(doc: Any, text: str) -> None:
    """
    Add paragraphs to a python-docx Document with basic markdown rendering.

    Handles: **bold**, ### headings (H3), - bullet lists.
    Anything else is added as a plain paragraph.
    """
    import re

    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        # Heading
        heading_match = re.match(r"^(#{1,3})\s+(.+)", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            doc.add_heading(heading_match.group(2), level=min(level + 1, 4))
            continue
        # Bullet
        if stripped.startswith("- ") or stripped.startswith("* "):
            p = doc.add_paragraph(stripped[2:], style="List Bullet")
        else:
            p = doc.add_paragraph()
        # Inline bold: **text**
        parts = re.split(r"\*\*(.+?)\*\*", stripped if not stripped.startswith(("- ", "* ")) else stripped[2:])
        if len(parts) > 1:
            p.clear()
            for i, part in enumerate(parts):
                run = p.add_run(part)
                run.bold = (i % 2 == 1)
