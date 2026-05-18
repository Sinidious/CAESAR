"""Per-chat episode summaries with embeddings (ADR-0034, v1.9).

The :data:`episode_summaries` table holds one summary per
``chat.completed`` audit row that the v1.9 ``memory.summarise``
worker has processed. The store wraps it with idempotent upsert,
recall-side ranking helpers, and a counter-bump for the recall
ranking model.

Two consumers in v1.9:

- :mod:`caesar.memory.extract`-style worker (built in #155) calls
  :meth:`EpisodesStore.upsert` to write a summary per audit row.
- Auto-recall in ``/v1/chat`` (built in #156) calls
  :meth:`EpisodesStore.list_recent` to fetch candidate summaries
  and :meth:`EpisodesStore.bump_recall` per summary it surfaces.

Audit-row side effects live in the writer methods — the same
audit-everything contract as the v1.8 :class:`FactsStore`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import episode_summaries
from caesar.log import get_logger

logger = get_logger("caesar.memory.episodes")


@dataclass(frozen=True, slots=True)
class Episode:
    """One row of :data:`episode_summaries`."""

    id: int
    audit_log_id: int
    summary: str
    embedding: list[float]
    model: str
    created_at: datetime
    last_recalled_at: datetime | None
    recall_count: int


def _now_utc() -> datetime:
    return datetime.now(UTC)


class EpisodesStore:
    """CRUD + recall counters for :data:`episode_summaries`."""

    def __init__(
        self,
        engine: AsyncEngine,
        audit: AuditLogger,
    ) -> None:
        self._engine = engine
        self._audit = audit

    # --- reads ----------------------------------------------------------

    async def get_by_audit_id(self, audit_log_id: int) -> Episode | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(episode_summaries).where(
                        episode_summaries.c.audit_log_id == audit_log_id
                    ),
                )
            ).first()
        if row is None:
            return None
        return _row_to_episode(row)

    async def list_recent(self, *, max_age_days: int) -> list[Episode]:
        """Return every episode younger than ``max_age_days``.

        Auto-recall's cosine search runs in Python against this list
        (mirrors the v0.4 semantic-recall pattern). ``max_age_days``
        bounds the candidate set so an operator with a year of
        conversation history doesn't pay full-scan cost per chat.
        """

        cutoff = _now_utc() - timedelta(days=max_age_days)
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                select(episode_summaries)
                .where(episode_summaries.c.created_at >= cutoff)
                .order_by(episode_summaries.c.created_at.desc()),
            )
            return [_row_to_episode(r) for r in rows]

    # --- writes ---------------------------------------------------------

    async def upsert(
        self,
        *,
        audit_log_id: int,
        summary: str,
        embedding: list[float],
        model: str,
    ) -> Episode:
        """Insert a new episode or replace an existing one (UNIQUE(audit_log_id)).

        Emits ``memory.episode.summarised`` on every successful write.
        The worker is idempotent by design — re-summarising the same
        row produces a single audit row recording the new summary.
        """

        now = _now_utc()
        existing = await self.get_by_audit_id(audit_log_id)
        if existing is None:
            async with self._engine.begin() as conn:
                result = await conn.execute(
                    insert(episode_summaries).values(
                        audit_log_id=audit_log_id,
                        summary=summary,
                        embedding=embedding,
                        model=model,
                        created_at=now,
                        last_recalled_at=None,
                        recall_count=0,
                    ),
                )
                inserted = result.inserted_primary_key
                if inserted is None:  # pragma: no cover - defensive
                    raise RuntimeError("episode_summaries insert returned no id")
                new_id = int(inserted[0])
            await self._audit.record(
                "memory.episode.summarised",
                {
                    "audit_log_id": audit_log_id,
                    "summary": summary,
                    "model": model,
                    "replaced_previous": False,
                },
            )
            return Episode(
                id=new_id,
                audit_log_id=audit_log_id,
                summary=summary,
                embedding=list(embedding),
                model=model,
                created_at=now,
                last_recalled_at=None,
                recall_count=0,
            )

        async with self._engine.begin() as conn:
            await conn.execute(
                update(episode_summaries)
                .where(episode_summaries.c.id == existing.id)
                .values(
                    summary=summary,
                    embedding=embedding,
                    model=model,
                    # created_at intentionally NOT bumped — that's the
                    # original audit row's timestamp; freshness should
                    # not reset on a re-summarisation.
                ),
            )
        await self._audit.record(
            "memory.episode.summarised",
            {
                "audit_log_id": audit_log_id,
                "summary": summary,
                "model": model,
                "replaced_previous": True,
            },
        )
        return Episode(
            id=existing.id,
            audit_log_id=audit_log_id,
            summary=summary,
            embedding=list(embedding),
            model=model,
            created_at=existing.created_at,
            last_recalled_at=existing.last_recalled_at,
            recall_count=existing.recall_count,
        )

    async def bump_recall(self, episode_id: int) -> None:
        """Mark an episode as surfaced by auto-recall.

        Pure counter update — no audit row from this call. The recall
        route emits :data:`memory.episode.recalled` separately with
        the cosine + freshness scores it actually computed.
        """

        now = _now_utc()
        async with self._engine.begin() as conn:
            await conn.execute(
                update(episode_summaries)
                .where(episode_summaries.c.id == episode_id)
                .values(
                    last_recalled_at=now,
                    recall_count=episode_summaries.c.recall_count + 1,
                ),
            )

    async def delete_by_audit_id(self, audit_log_id: int) -> bool:
        """Remove an episode by source audit id.

        Used by the retention sweep (ADR-0020) and operator-driven
        deletes; returns True iff a row was removed. Emits
        ``memory.episode.deleted`` so the timeline shows the loss.
        """

        existing = await self.get_by_audit_id(audit_log_id)
        if existing is None:
            return False
        async with self._engine.begin() as conn:
            await conn.execute(
                delete(episode_summaries).where(episode_summaries.c.id == existing.id),
            )
        await self._audit.record(
            "memory.episode.deleted",
            {
                "audit_log_id": audit_log_id,
                "summary": existing.summary,
            },
        )
        return True


def _ensure_utc(value: datetime | None) -> datetime | None:
    """SQLite (via aiosqlite) returns naive datetimes even when the column
    is declared ``DateTime(timezone=True)``. Coerce to UTC-aware so
    comparisons and audit timestamps stay consistent across read paths."""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _row_to_episode(row: object) -> Episode:
    """Coerce a SQLAlchemy Row into the public :class:`Episode` shape."""

    embedding = row.embedding  # type: ignore[attr-defined]
    if not isinstance(embedding, list):  # pragma: no cover - JSON column always returns list
        embedding = list(embedding)
    created_at = _ensure_utc(row.created_at)  # type: ignore[attr-defined]
    assert created_at is not None  # NOT NULL on the schema
    return Episode(
        id=int(row.id),  # type: ignore[attr-defined]
        audit_log_id=int(row.audit_log_id),  # type: ignore[attr-defined]
        summary=str(row.summary),  # type: ignore[attr-defined]
        embedding=[float(v) for v in embedding],
        model=str(row.model),  # type: ignore[attr-defined]
        created_at=created_at,
        last_recalled_at=_ensure_utc(row.last_recalled_at),  # type: ignore[attr-defined]
        recall_count=int(row.recall_count),  # type: ignore[attr-defined]
    )
