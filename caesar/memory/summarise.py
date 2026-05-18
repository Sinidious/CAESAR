"""Episode summariser (ADR-0034, v1.9).

Twin of v1.8's :class:`caesar.memory.extract.MemoryExtractor`. Polls
recent ``chat.completed`` audit rows, asks an LLM for a 1-2 sentence
summary via :func:`gateway.complete(..., task="memory_summarise")`,
embeds the summary via the existing :class:`Embedder`, and writes
the result through :class:`caesar.memory.episodes.EpisodesStore`.

Three design pieces from ADR-0034 §2 land here:

- **Cursor**: ``memory_summarise_cursor`` singleton row tracks the
  highest ``audit_log.id`` already processed.
- **Task-routed gateway**: extraction goes through
  ``gateway.complete(..., task="memory_summarise")`` so operators
  can run it on a cheap local Ollama model per ADR-0026.
- **Cursor always advances**: bad output, unusable payloads, and
  provider failures don't lock the queue. Empty summaries are
  valid (the audit row is written so auto-recall ignores them, the
  cursor advances).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, memory_summarise_cursor
from caesar.llm.embeddings import Embedder
from caesar.llm.gateway import ChatMessage, LLMGateway
from caesar.log import get_logger
from caesar.memory.episodes import EpisodesStore

logger = get_logger("caesar.memory.summarise")

MEMORY_SUMMARISE_TASK = "memory_summarise"

SUMMARY_SYSTEM_PROMPT = """\
You are CAESAR's episode summariser. Read the operator's conversation
with CAESAR below and produce a 1-2 sentence summary capturing what
was discussed, in the third person and past tense — as if the
summary were a calendar note someone would skim later.

Examples:

  "We discussed the operator's trouble sleeping; CAESAR suggested
   lowering the bedroom thermostat to 65°F and tracking sleep for a
   week."

  "The operator asked about packing for their Portugal trip; CAESAR
   recommended layered clothing and pointed at the calendar invite
   for dates."

Return ONLY the summary text. No prose, no labels, no markdown.

If the exchange is trivial (a brief acknowledgement, a single
"thanks", a one-line factual question with no context) return an
empty string — auto-recall will skip it and the cursor still
advances.
"""


@dataclass(frozen=True, slots=True)
class SummariseBatchResult:
    """Outcome of one :meth:`MemorySummariser.summarise_once` run."""

    rows_processed: int
    episodes_written: int
    rows_skipped: int


def _format_chat_for_summary(payload: dict[str, Any]) -> str | None:
    """Render a ``chat.completed`` payload as a readable transcript.

    Returns ``None`` if the row lacks enough structure to summarise.
    """

    messages = payload.get("messages")
    reply = payload.get("reply")
    if not isinstance(messages, list) or not isinstance(reply, str):
        return None

    lines: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role == "user" and isinstance(content, str) and content.strip():
            lines.append(f"Operator: {content.strip()}")
    if not lines:
        return None

    lines.append(f"CAESAR: {reply.strip()}")
    return "\n".join(lines)


class MemorySummariser:
    """Background loop that turns ``chat.completed`` rows into episode summaries."""

    def __init__(
        self,
        engine: AsyncEngine,
        gateway: LLMGateway,
        embedder: Embedder,
        episodes: EpisodesStore,
        audit: AuditLogger,
        *,
        interval_seconds: float = 60.0,
        batch_size: int = 4,
    ) -> None:
        self._engine = engine
        self._gateway = gateway
        self._embedder = embedder
        self._episodes = episodes
        self._audit = audit
        self._interval_seconds = interval_seconds
        self._batch_size = batch_size
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    # --- cursor helpers (mirror MemoryExtractor) ----------------------

    async def _read_cursor(self) -> int:
        async with self._engine.connect() as conn:
            row = (await conn.execute(select(memory_summarise_cursor))).first()
        if row is None:
            return 0
        return int(row.last_audit_id)

    async def _write_cursor(self, value: int) -> None:
        now = datetime.now(UTC)
        async with self._engine.begin() as conn:
            existing = (await conn.execute(select(memory_summarise_cursor))).first()
            if existing is None:
                await conn.execute(
                    insert(memory_summarise_cursor).values(
                        id=1,
                        last_audit_id=value,
                        updated_at=now,
                    )
                )
            else:
                await conn.execute(
                    update(memory_summarise_cursor)
                    .where(memory_summarise_cursor.c.id == existing.id)
                    .values(last_audit_id=value, updated_at=now)
                )

    async def _fetch_batch(self, after_id: int) -> list[dict[str, Any]]:
        stmt = (
            select(audit_log.c.id, audit_log.c.payload)
            .where(audit_log.c.event_type == "chat.completed")
            .where(audit_log.c.id > after_id)
            .order_by(audit_log.c.id)
            .limit(self._batch_size)
        )
        async with self._engine.connect() as conn:
            return [dict(r) for r in (await conn.execute(stmt)).mappings()]

    # --- one row, one summary -----------------------------------------

    async def _summarise(self, transcript: str) -> str:
        """Call the LLM for one transcript; return cleaned summary text."""

        try:
            response = await self._gateway.complete(
                [ChatMessage(role="user", content=transcript)],
                system=SUMMARY_SYSTEM_PROMPT,
                task=MEMORY_SUMMARISE_TASK,
            )
        except Exception as exc:
            logger.warning(
                "memory.summarise.llm_failed",
                error=type(exc).__name__,
                message=str(exc),
            )
            return ""
        return response.content.strip()

    async def _embed(self, summary: str) -> list[float] | None:
        """Embed one summary; return ``None`` on embedder failure."""

        try:
            vectors = await self._embedder.embed([summary])
        except Exception as exc:
            logger.warning(
                "memory.summarise.embed_failed",
                error=type(exc).__name__,
                message=str(exc),
            )
            return None
        if not vectors:
            return None
        return list(vectors[0])

    async def summarise_once(self) -> SummariseBatchResult:
        """Process one batch. Idempotent given a fixed cursor + rows."""

        cursor = await self._read_cursor()
        rows = await self._fetch_batch(cursor)
        if not rows:
            return SummariseBatchResult(0, 0, 0)

        written = 0
        skipped = 0
        max_id = cursor
        for row in rows:
            audit_id = int(row["id"])
            payload = row["payload"] or {}
            transcript = _format_chat_for_summary(payload)
            if transcript is None:
                # Unusable payload; advance the cursor without an
                # episode row. Audit so the timeline shows the skip.
                await self._audit.record(
                    "memory.episode.summarise_skipped",
                    {"audit_log_id": audit_id, "reason": "unusable_payload"},
                )
                skipped += 1
                max_id = audit_id
                continue

            summary = await self._summarise(transcript)
            if not summary:
                await self._audit.record(
                    "memory.episode.summarise_skipped",
                    {"audit_log_id": audit_id, "reason": "empty_summary"},
                )
                skipped += 1
                max_id = audit_id
                continue

            embedding = await self._embed(summary)
            if embedding is None:
                await self._audit.record(
                    "memory.episode.summarise_failed",
                    {"audit_log_id": audit_id, "reason": "embed_failed"},
                )
                skipped += 1
                max_id = audit_id
                continue

            await self._episodes.upsert(
                audit_log_id=audit_id,
                summary=summary,
                embedding=embedding,
                model=self._embedder.model,
            )
            written += 1
            max_id = audit_id

        await self._write_cursor(max_id)
        logger.info(
            "memory.summarise.batch",
            rows_processed=len(rows),
            episodes_written=written,
            rows_skipped=skipped,
            cursor_advanced_to=max_id,
        )
        return SummariseBatchResult(
            rows_processed=len(rows),
            episodes_written=written,
            rows_skipped=skipped,
        )

    # --- background lifecycle -----------------------------------------

    async def _loop(self) -> None:
        while True:
            try:
                await self.summarise_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "memory.summarise.loop_error",
                    error=type(exc).__name__,
                    message=str(exc),
                )
            try:
                await asyncio.sleep(self._interval_seconds)
            except asyncio.CancelledError:
                raise

    def start_background(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="memory.summarise.loop")
        logger.info(
            "memory.summarise.started",
            interval_seconds=self._interval_seconds,
            batch_size=self._batch_size,
        )

    async def stop_background(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        logger.info("memory.summarise.stopped")
