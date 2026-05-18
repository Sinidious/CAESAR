"""Tests for the v1.9 episode-summaries store (ADR-0034)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, episode_summaries
from caesar.memory.episodes import Episode, EpisodesStore


@pytest.fixture
async def audit(engine: AsyncEngine) -> AsyncIterator[AuditLogger]:
    yield AuditLogger(engine, max_string_chars=4096)


@pytest.fixture
async def store(engine: AsyncEngine, audit: AuditLogger) -> AsyncIterator[EpisodesStore]:
    yield EpisodesStore(engine, audit)


async def _audit_events(engine: AsyncEngine, event_type: str) -> list[dict[str, Any]]:
    async with engine.begin() as conn:
        result = await conn.execute(
            select(audit_log.c.event_type, audit_log.c.payload).where(
                audit_log.c.event_type == event_type
            )
        )
        return [{"event_type": r.event_type, "payload": r.payload} for r in result]


async def _seed_chat_completed(engine: AsyncEngine) -> int:
    """Insert a fake chat.completed row; returns its audit_log.id."""

    async with engine.begin() as conn:
        result = await conn.execute(
            insert(audit_log).values(
                ts=datetime.now(UTC),
                event_type="chat.completed",
                payload={"decision_id": "x", "reply": "ok"},
            )
        )
        return int(result.inserted_primary_key[0])  # type: ignore[index]


# --- schema ---------------------------------------------------------------


async def test_episode_summaries_table_exists(engine: AsyncEngine) -> None:
    """Migration created the table; the empty select returns no rows."""

    async with engine.connect() as conn:
        result = await conn.execute(select(episode_summaries.c.id))
        assert list(result) == []


# --- get_by_audit_id ------------------------------------------------------


async def test_get_by_audit_id_missing_returns_none(store: EpisodesStore) -> None:
    assert await store.get_by_audit_id(42) is None


# --- upsert: insert -------------------------------------------------------


async def test_upsert_inserts_new_episode_with_audit_row(
    engine: AsyncEngine, store: EpisodesStore
) -> None:
    audit_id = await _seed_chat_completed(engine)
    episode = await store.upsert(
        audit_log_id=audit_id,
        summary="We discussed sleep trouble; CAESAR suggested thermostat tweak.",
        embedding=[0.1, 0.2, 0.3],
        model="voyage-3.5",
    )
    assert isinstance(episode, Episode)
    assert episode.audit_log_id == audit_id
    assert episode.summary.startswith("We discussed sleep trouble")
    assert episode.embedding == [0.1, 0.2, 0.3]
    assert episode.model == "voyage-3.5"
    assert episode.recall_count == 0
    assert episode.last_recalled_at is None

    rows = await _audit_events(engine, "memory.episode.summarised")
    assert len(rows) == 1
    payload = rows[0]["payload"]
    assert payload["audit_log_id"] == audit_id
    assert payload["model"] == "voyage-3.5"
    assert payload["replaced_previous"] is False


# --- upsert: idempotent replace -----------------------------------------


async def test_upsert_replaces_existing_in_place(engine: AsyncEngine, store: EpisodesStore) -> None:
    audit_id = await _seed_chat_completed(engine)
    first = await store.upsert(
        audit_log_id=audit_id,
        summary="First take",
        embedding=[0.1, 0.2],
        model="m1",
    )
    second = await store.upsert(
        audit_log_id=audit_id,
        summary="Better take",
        embedding=[0.9, 0.8],
        model="m2",
    )

    # Same row id — UNIQUE(audit_log_id) enforces idempotency.
    assert first.id == second.id
    assert second.summary == "Better take"
    assert second.embedding == [0.9, 0.8]
    assert second.model == "m2"
    # created_at preserved from the original write — freshness shouldn't
    # reset on re-summarisation.
    assert second.created_at == first.created_at

    # Two audit rows: insert + replace.
    rows = await _audit_events(engine, "memory.episode.summarised")
    assert len(rows) == 2
    assert rows[0]["payload"]["replaced_previous"] is False
    assert rows[1]["payload"]["replaced_previous"] is True

    # One row in the table — replacement, not duplication.
    async with engine.connect() as conn:
        result = await conn.execute(select(episode_summaries.c.id))
        assert len(list(result)) == 1


# --- list_recent ----------------------------------------------------------


async def test_list_recent_empty(store: EpisodesStore) -> None:
    assert await store.list_recent(max_age_days=30) == []


async def test_list_recent_filters_by_age_and_orders_desc(
    engine: AsyncEngine, store: EpisodesStore
) -> None:
    """Inserts three rows at staggered ages; only the fresh ones come back."""

    # Seed three audit rows and three episodes.
    ids = [await _seed_chat_completed(engine) for _ in range(3)]
    for audit_id in ids:
        await store.upsert(
            audit_log_id=audit_id,
            summary=f"episode for audit {audit_id}",
            embedding=[0.0],
            model="m",
        )

    # Backdate them: old, mid, fresh.
    async with engine.begin() as conn:
        now = datetime.now(UTC)
        for offset_days, audit_id in zip([100, 20, 1], ids, strict=True):
            await conn.execute(
                update(episode_summaries)
                .where(episode_summaries.c.audit_log_id == audit_id)
                .values(created_at=now - timedelta(days=offset_days))
            )

    rows = await store.list_recent(max_age_days=30)
    # Old (100 days) excluded; mid (20) + fresh (1) included; fresh first.
    audit_ids_returned = [e.audit_log_id for e in rows]
    assert audit_ids_returned == [ids[2], ids[1]]


# --- bump_recall ---------------------------------------------------------


async def test_bump_recall_increments_counter_and_timestamp(
    engine: AsyncEngine, store: EpisodesStore
) -> None:
    audit_id = await _seed_chat_completed(engine)
    episode = await store.upsert(
        audit_log_id=audit_id,
        summary="x",
        embedding=[0.0],
        model="m",
    )
    assert episode.recall_count == 0
    assert episode.last_recalled_at is None

    await store.bump_recall(episode.id)
    await store.bump_recall(episode.id)

    refreshed = await store.get_by_audit_id(audit_id)
    assert refreshed is not None
    assert refreshed.recall_count == 2
    assert refreshed.last_recalled_at is not None


async def test_bump_recall_does_not_audit(engine: AsyncEngine, store: EpisodesStore) -> None:
    """The recall audit row is emitted by the route, not the store —
    the store doesn't have the cosine score to record."""

    audit_id = await _seed_chat_completed(engine)
    episode = await store.upsert(
        audit_log_id=audit_id,
        summary="x",
        embedding=[0.0],
        model="m",
    )
    await store.bump_recall(episode.id)

    rows = await _audit_events(engine, "memory.episode.recalled")
    assert rows == []


# --- delete --------------------------------------------------------------


async def test_delete_existing_returns_true_and_audits(
    engine: AsyncEngine, store: EpisodesStore
) -> None:
    audit_id = await _seed_chat_completed(engine)
    await store.upsert(
        audit_log_id=audit_id,
        summary="to be deleted",
        embedding=[0.0],
        model="m",
    )
    removed = await store.delete_by_audit_id(audit_id)
    assert removed is True
    assert await store.get_by_audit_id(audit_id) is None

    rows = await _audit_events(engine, "memory.episode.deleted")
    assert len(rows) == 1
    assert rows[0]["payload"]["audit_log_id"] == audit_id
    assert rows[0]["payload"]["summary"] == "to be deleted"


async def test_delete_missing_returns_false_no_audit(
    engine: AsyncEngine, store: EpisodesStore
) -> None:
    removed = await store.delete_by_audit_id(9999)
    assert removed is False
    assert await _audit_events(engine, "memory.episode.deleted") == []
