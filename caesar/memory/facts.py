"""Personal-facts store (ADR-0033, v1.8).

CAESAR's operator-visible memory of "what you told me". One row per
fact, keyed by a dot-namespaced identifier (``dog.name``,
``preference.coffee``, ``address.city``). Facts update in place: when
the operator's value contradicts the stored one, ``value`` overwrites
and an audit row records the change.

The store is intentionally narrow:

- :class:`Fact` is the canonical row shape (read-only).
- :class:`FactsStore` exposes the three writers
  (:meth:`upsert`, :meth:`confirm`, :meth:`delete`) plus the two
  readers (:meth:`get`, :meth:`list_all`).
- Every write emits one audit-log row so the change history is
  replayable in the dashboard / by `git blame`-style debugging.

The extraction worker (v1.8, ADR-0033 §2) is the canonical writer;
operators editing facts via the dashboard call the same methods so
operator overrides and machine extraction share one path.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, personal_facts
from caesar.log import get_logger

logger = get_logger("caesar.memory.facts")


@dataclass(frozen=True, slots=True)
class Fact:
    """One row of :data:`personal_facts`."""

    id: int
    key: str
    value: str
    confidence: float
    first_seen_at: datetime
    last_confirmed_at: datetime
    source_audit_id: int | None


@dataclass(frozen=True, slots=True)
class RankedFact:
    """A :class:`Fact` plus the importance score that ordered it.

    Importance is computed at retrieval time (ADR-0034 §4); no column
    is added to ``personal_facts``. The score breakdown is exposed so
    the dashboard can show *why* a fact ranks where it does.
    """

    fact: Fact
    importance: float
    freshness: float
    edit_weight: float
    edit_count: int


# Defaults match :class:`caesar.config.FactsImportanceSettings` so
# call sites without a settings instance (tests, ad-hoc scripts) get
# the same shape as production.
DEFAULT_FACTS_HALFLIFE_DAYS = 60.0
DEFAULT_FACTS_EDIT_WEIGHT_SCALE = 0.5


def compute_fact_importance(
    fact: Fact,
    *,
    edit_count: int,
    now: datetime,
    halflife_days: float = DEFAULT_FACTS_HALFLIFE_DAYS,
    edit_weight_scale: float = DEFAULT_FACTS_EDIT_WEIGHT_SCALE,
) -> RankedFact:
    """Score one fact for retrieval-time ranking (ADR-0034 §4).

    ``importance = freshness * confidence * edit_weight`` where:

    - ``freshness = exp(-age_days / halflife_days)`` decays smoothly
      so a 3-month-old fact at the default 60d halflife sits at
      ``exp(-1.5) ~ 0.22``.
    - ``edit_weight = 1.0 + edit_weight_scale * edit_count`` rewards
      operator interest — every dashboard correction adds linear
      weight. Operator edits are *the* strongest signal that a fact
      matters; the multiplier surfaces it in ranking.

    Pure function: deterministic given inputs, no I/O.
    """

    # SQLite via aiosqlite occasionally returns naive datetimes even
    # when the column is tz-aware; coerce so subtraction with the
    # aware ``now`` doesn't blow up under those conditions.
    last_confirmed = fact.last_confirmed_at
    if last_confirmed.tzinfo is None:
        last_confirmed = last_confirmed.replace(tzinfo=UTC)
    age_seconds = max((now - last_confirmed).total_seconds(), 0.0)
    age_days = age_seconds / 86400.0
    freshness = math.exp(-age_days / halflife_days)
    edit_weight = 1.0 + edit_weight_scale * max(edit_count, 0)
    importance = freshness * fact.confidence * edit_weight
    return RankedFact(
        fact=fact,
        importance=importance,
        freshness=freshness,
        edit_weight=edit_weight,
        edit_count=edit_count,
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


class FactsStore:
    """CRUD for :data:`personal_facts` with audit-row side effects."""

    def __init__(
        self,
        engine: AsyncEngine,
        audit: AuditLogger,
        *,
        halflife_days: float = DEFAULT_FACTS_HALFLIFE_DAYS,
        edit_weight_scale: float = DEFAULT_FACTS_EDIT_WEIGHT_SCALE,
    ) -> None:
        self._engine = engine
        self._audit = audit
        self._halflife_days = halflife_days
        self._edit_weight_scale = edit_weight_scale

    # --- reads ----------------------------------------------------------

    async def get(self, key: str) -> Fact | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(personal_facts).where(personal_facts.c.key == key),
                )
            ).first()
        if row is None:
            return None
        return _row_to_fact(row)

    async def get_by_id(self, fact_id: int) -> Fact | None:
        """Return one fact by primary key, or ``None`` if missing.

        The dashboard (ADR-0033 §5) routes edits/deletes by id so URLs
        don't need to URL-encode dot-namespaced keys.
        """

        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(personal_facts).where(personal_facts.c.id == fact_id),
                )
            ).first()
        if row is None:
            return None
        return _row_to_fact(row)

    async def list_all(self) -> list[Fact]:
        """Return every fact, ordered by **importance** (ADR-0034 §4).

        Importance = ``freshness * confidence * edit_weight``. Retrieval
        auto-inject (ADR-0033 §3) consumes the head of this list — the
        cap now drops the *least-important* facts first, instead of
        the oldest-confirmed ones.

        See :meth:`list_ranked` when the caller (dashboard) needs to
        display the score itself, not just the order.
        """

        ranked = await self.list_ranked()
        return [r.fact for r in ranked]

    async def list_ranked(self) -> list[RankedFact]:
        """Return every fact decorated with its importance score.

        Computes ``edit_count`` per key via a single scan of
        ``audit_log`` for ``memory.fact.user_edited`` rows. The
        operator's edit history is bounded by hand (typical: <100
        edits lifetime per ADR-0034 §4), so an in-memory count is
        cheaper than a stored counter we'd have to keep in sync.
        """

        async with self._engine.connect() as conn:
            rows = await conn.execute(select(personal_facts))
            facts = [_row_to_fact(r) for r in rows]
            edit_rows = await conn.execute(
                select(audit_log.c.payload).where(
                    audit_log.c.event_type == "memory.fact.user_edited"
                )
            )
            edit_payloads = [r.payload for r in edit_rows]

        edit_counts: dict[str, int] = {}
        for payload in edit_payloads:
            if not isinstance(payload, dict):
                continue
            key = payload.get("key")
            if not isinstance(key, str):
                continue
            edit_counts[key] = edit_counts.get(key, 0) + 1

        now = _now_utc()
        ranked = [
            compute_fact_importance(
                fact,
                edit_count=edit_counts.get(fact.key, 0),
                now=now,
                halflife_days=self._halflife_days,
                edit_weight_scale=self._edit_weight_scale,
            )
            for fact in facts
        ]
        ranked.sort(key=lambda r: r.importance, reverse=True)
        return ranked

    # --- writes ---------------------------------------------------------

    async def upsert(
        self,
        *,
        key: str,
        value: str,
        confidence: float = 1.0,
        source_audit_id: int | None = None,
    ) -> Fact:
        """Insert a new fact or update an existing one (UNIQUE(key)).

        Emits ``memory.fact.added`` when the key is new,
        ``memory.fact.updated`` when the value changed, or
        ``memory.fact.confirmed`` when the same value re-arrives.
        """

        now = _now_utc()
        existing = await self.get(key)
        if existing is None:
            async with self._engine.begin() as conn:
                result = await conn.execute(
                    insert(personal_facts).values(
                        key=key,
                        value=value,
                        confidence=confidence,
                        first_seen_at=now,
                        last_confirmed_at=now,
                        source_audit_id=source_audit_id,
                    ),
                )
                inserted = result.inserted_primary_key
                if inserted is None:  # pragma: no cover - defensive
                    raise RuntimeError("personal_facts insert returned no id")
                new_id = int(inserted[0])
            await self._audit.record(
                "memory.fact.added",
                {
                    "key": key,
                    "value": value,
                    "confidence": confidence,
                    "source_audit_id": source_audit_id,
                },
            )
            return Fact(
                id=new_id,
                key=key,
                value=value,
                confidence=confidence,
                first_seen_at=now,
                last_confirmed_at=now,
                source_audit_id=source_audit_id,
            )

        if existing.value == value:
            # Same value re-arriving — bump last_confirmed_at and the
            # confidence ratchet, audit as confirmed (not updated).
            new_confidence = max(existing.confidence, confidence)
            async with self._engine.begin() as conn:
                await conn.execute(
                    update(personal_facts)
                    .where(personal_facts.c.id == existing.id)
                    .values(
                        confidence=new_confidence,
                        last_confirmed_at=now,
                        source_audit_id=source_audit_id,
                    ),
                )
            await self._audit.record(
                "memory.fact.confirmed",
                {
                    "key": key,
                    "value": value,
                    "confidence": new_confidence,
                    "source_audit_id": source_audit_id,
                },
            )
            return Fact(
                id=existing.id,
                key=key,
                value=value,
                confidence=new_confidence,
                first_seen_at=existing.first_seen_at,
                last_confirmed_at=now,
                source_audit_id=source_audit_id,
            )

        # Value differs — overwrite and audit the change with both
        # old and new values.
        async with self._engine.begin() as conn:
            await conn.execute(
                update(personal_facts)
                .where(personal_facts.c.id == existing.id)
                .values(
                    value=value,
                    confidence=confidence,
                    last_confirmed_at=now,
                    source_audit_id=source_audit_id,
                ),
            )
        await self._audit.record(
            "memory.fact.updated",
            {
                "key": key,
                "old_value": existing.value,
                "new_value": value,
                "confidence": confidence,
                "source_audit_id": source_audit_id,
            },
        )
        return Fact(
            id=existing.id,
            key=key,
            value=value,
            confidence=confidence,
            first_seen_at=existing.first_seen_at,
            last_confirmed_at=now,
            source_audit_id=source_audit_id,
        )

    async def delete(self, key: str, *, reason: str = "operator") -> bool:
        """Delete a fact by key. Returns ``True`` iff a row was removed.

        Emits ``memory.fact.deleted`` carrying the prior value and the
        deletion reason ("operator" for dashboard edits, "system" for
        extraction-side cleanups).
        """

        existing = await self.get(key)
        if existing is None:
            return False
        async with self._engine.begin() as conn:
            await conn.execute(
                delete(personal_facts).where(personal_facts.c.id == existing.id),
            )
        await self._audit.record(
            "memory.fact.deleted",
            {
                "key": key,
                "value": existing.value,
                "reason": reason,
            },
        )
        return True

    async def user_edit(
        self,
        *,
        key: str,
        value: str,
        confidence: float = 1.0,
    ) -> Fact:
        """Operator-driven write from the dashboard.

        Functionally identical to :meth:`upsert` but emits a distinct
        ``memory.fact.user_edited`` audit row so the dashboard can
        filter operator corrections from machine extraction.
        """

        fact = await self.upsert(key=key, value=value, confidence=confidence)
        await self._audit.record(
            "memory.fact.user_edited",
            {
                "key": key,
                "value": value,
                "confidence": confidence,
            },
        )
        return fact

    async def user_delete(self, key: str) -> bool:
        """Operator-driven delete from the dashboard."""

        existing = await self.get(key)
        if existing is None:
            return False
        async with self._engine.begin() as conn:
            await conn.execute(
                delete(personal_facts).where(personal_facts.c.id == existing.id),
            )
        await self._audit.record(
            "memory.fact.user_deleted",
            {
                "key": key,
                "value": existing.value,
            },
        )
        return True


def _row_to_fact(row: object) -> Fact:
    """Coerce a SQLAlchemy Row into the public :class:`Fact` shape."""

    # ``row`` is a SQLAlchemy Row; attribute access works against
    # column names directly.
    return Fact(
        id=int(row.id),  # type: ignore[attr-defined]
        key=str(row.key),  # type: ignore[attr-defined]
        value=str(row.value),  # type: ignore[attr-defined]
        confidence=float(row.confidence),  # type: ignore[attr-defined]
        first_seen_at=row.first_seen_at,  # type: ignore[attr-defined]
        last_confirmed_at=row.last_confirmed_at,  # type: ignore[attr-defined]
        source_audit_id=(
            int(row.source_audit_id)  # type: ignore[attr-defined]
            if row.source_audit_id is not None  # type: ignore[attr-defined]
            else None
        ),
    )
