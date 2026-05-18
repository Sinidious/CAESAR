"""Tests for the v1.9 episode auto-recall path (ADR-0034 §3)."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, episode_summaries
from caesar.memory.episodes import EpisodesStore
from caesar.memory.recall import (
    EpisodeRecaller,
    _cosine,
    _freshness,
    _recall_weight,
)


class _FakeEmbedder:
    """Embedder stand-in: returns canned vectors, records calls."""

    dimension = 4
    model = "fake-embed-4"

    def __init__(self, vectors: list[list[float]] | None = None) -> None:
        self._vectors = list(vectors) if vectors else [[1.0, 0.0, 0.0, 0.0]]
        self.calls: list[list[str]] = []
        self.fail: Exception | None = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail is not None:
            raise self.fail
        out: list[list[float]] = []
        for _ in texts:
            out.append(self._vectors.pop(0) if self._vectors else [0.0] * self.dimension)
        return out


@pytest.fixture
async def audit(engine: AsyncEngine) -> AsyncIterator[AuditLogger]:
    yield AuditLogger(engine, max_string_chars=4096)


@pytest.fixture
async def episodes(engine: AsyncEngine, audit: AuditLogger) -> AsyncIterator[EpisodesStore]:
    yield EpisodesStore(engine, audit)


async def _seed_chat(engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(
            insert(audit_log).values(
                ts=datetime.now(UTC),
                event_type="chat.completed",
                payload={"decision_id": "x", "reply": "ok"},
            )
        )
        return int(result.inserted_primary_key[0])  # type: ignore[index]


async def _seed_episode(
    engine: AsyncEngine,
    store: EpisodesStore,
    *,
    summary: str,
    embedding: list[float],
    age_days: float = 0.0,
    recall_count: int = 0,
) -> int:
    """Seed an episode with optional backdate + recall count.

    Returns the episode's audit_log_id.
    """

    audit_id = await _seed_chat(engine)
    await store.upsert(
        audit_log_id=audit_id,
        summary=summary,
        embedding=embedding,
        model="m",
    )
    # Backdate / set recall_count directly so tests can target specific
    # ranking inputs.
    async with engine.begin() as conn:
        now = datetime.now(UTC)
        await conn.execute(
            update(episode_summaries)
            .where(episode_summaries.c.audit_log_id == audit_id)
            .values(
                created_at=now - timedelta(days=age_days),
                recall_count=recall_count,
            )
        )
    return audit_id


async def _audit_events(engine: AsyncEngine, event_type: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        result = await conn.execute(
            select(audit_log.c.payload).where(audit_log.c.event_type == event_type)
        )
        return [{"payload": r.payload} for r in result]


# --- pure scoring helpers ----------------------------------------------


def test_cosine_orthogonal_is_zero() -> None:
    assert _cosine([1.0, 0.0], [0.0, 1.0]) == 0.0


def test_cosine_identical_is_one() -> None:
    assert _cosine([0.5, 0.5], [0.5, 0.5]) == pytest.approx(1.0)


def test_cosine_zero_vector_returns_zero() -> None:
    assert _cosine([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert _cosine([1.0, 1.0], [0.0, 0.0]) == 0.0


def test_cosine_mismatched_dimensions_returns_zero() -> None:
    """Operator switched embedder mid-stream; old vectors are dead weight, not crashes."""

    assert _cosine([1.0, 0.0, 0.0], [1.0, 0.0]) == 0.0


def test_freshness_today_is_one() -> None:
    now = datetime.now(UTC)
    assert _freshness(now, now=now, halflife_days=30.0) == pytest.approx(1.0)


def test_freshness_decays_with_age() -> None:
    """Freshness is exp(-age/halflife); at age==halflife it's 1/e (~0.368)."""

    now = datetime.now(UTC)
    at_halflife = _freshness(now - timedelta(days=30), now=now, halflife_days=30.0)
    at_double = _freshness(now - timedelta(days=60), now=now, halflife_days=30.0)
    assert at_halflife == pytest.approx(math.exp(-1), rel=1e-6)
    assert at_double == pytest.approx(math.exp(-2), rel=1e-6)
    assert at_double < at_halflife < 1.0


def test_freshness_clamps_negative_age_to_zero() -> None:
    """Clock skew / future timestamps shouldn't produce freshness > 1."""

    now = datetime.now(UTC)
    future = now + timedelta(days=5)
    assert _freshness(future, now=now, halflife_days=30.0) == pytest.approx(1.0)


def test_recall_weight_no_recalls_is_one() -> None:
    assert _recall_weight(0, scale=0.25) == pytest.approx(1.0)


def test_recall_weight_grows_with_recalls() -> None:
    """log1p shape: doubles slowly enough that one viral episode doesn't bury others."""

    w_few = _recall_weight(3, scale=0.25)
    w_many = _recall_weight(30, scale=0.25)
    assert w_many > w_few
    assert w_few == pytest.approx(1.0 + 0.25 * math.log1p(3))


# --- EpisodeRecaller: empty / no-op paths ------------------------------


async def test_recall_empty_query_returns_empty(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    recaller = EpisodeRecaller(episodes, _FakeEmbedder(), audit)
    assert await recaller.recall("") == []
    assert await recaller.recall("   ") == []


async def test_recall_no_episodes_returns_empty(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    recaller = EpisodeRecaller(episodes, _FakeEmbedder(), audit)
    assert await recaller.recall("anything") == []


async def test_recall_embedder_failure_returns_empty(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    await _seed_episode(engine, episodes, summary="x", embedding=[1.0, 0.0, 0.0, 0.0])
    embedder = _FakeEmbedder()
    embedder.fail = RuntimeError("voyage down")
    recaller = EpisodeRecaller(episodes, embedder, audit)
    assert await recaller.recall("anything") == []


# --- threshold + ranking ----------------------------------------------


async def test_recall_filters_below_similarity_threshold(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """A perfectly-orthogonal episode never lands in the surfaced set."""

    await _seed_episode(engine, episodes, summary="unrelated", embedding=[0.0, 1.0, 0.0, 0.0])
    recaller = EpisodeRecaller(
        episodes,
        _FakeEmbedder([[1.0, 0.0, 0.0, 0.0]]),
        audit,
        similarity_threshold=0.45,
    )
    assert await recaller.recall("anything") == []


async def test_recall_returns_top_k_above_threshold(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """Top-K cap holds and ordering is score-descending."""

    # Three matching episodes, all cosine == 1.0 (identical embeddings),
    # ranked by freshness * recall_weight.
    fresh = await _seed_episode(
        engine, episodes, summary="fresh", embedding=[1.0, 0.0, 0.0, 0.0], age_days=1
    )
    mid = await _seed_episode(
        engine, episodes, summary="mid", embedding=[1.0, 0.0, 0.0, 0.0], age_days=15
    )
    old = await _seed_episode(
        engine, episodes, summary="old", embedding=[1.0, 0.0, 0.0, 0.0], age_days=80
    )
    recaller = EpisodeRecaller(
        episodes,
        _FakeEmbedder([[1.0, 0.0, 0.0, 0.0]]),
        audit,
        top_k=2,
    )
    surfaced = await recaller.recall("query")
    assert [r.episode.audit_log_id for r in surfaced] == [fresh, mid]
    del old


async def test_recall_weight_boosts_repeatedly_recalled_episodes(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """Two episodes with equal cosine + freshness; the one with recall history wins."""

    high = await _seed_episode(
        engine,
        episodes,
        summary="popular",
        embedding=[1.0, 0.0, 0.0, 0.0],
        age_days=5,
        recall_count=20,
    )
    low = await _seed_episode(
        engine,
        episodes,
        summary="unpopular",
        embedding=[1.0, 0.0, 0.0, 0.0],
        age_days=5,
        recall_count=0,
    )
    recaller = EpisodeRecaller(
        episodes,
        _FakeEmbedder([[1.0, 0.0, 0.0, 0.0]]),
        audit,
        top_k=2,
    )
    surfaced = await recaller.recall("query")
    assert [r.episode.audit_log_id for r in surfaced] == [high, low]


async def test_recall_filters_by_max_age(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """Episodes past max_age_days don't make it into the candidate set."""

    in_window = await _seed_episode(
        engine, episodes, summary="in", embedding=[1.0, 0.0, 0.0, 0.0], age_days=10
    )
    too_old = await _seed_episode(
        engine, episodes, summary="out", embedding=[1.0, 0.0, 0.0, 0.0], age_days=200
    )
    recaller = EpisodeRecaller(
        episodes,
        _FakeEmbedder([[1.0, 0.0, 0.0, 0.0]]),
        audit,
        max_age_days=90,
    )
    surfaced = await recaller.recall("query")
    assert [r.episode.audit_log_id for r in surfaced] == [in_window]
    del too_old


# --- audit + counter side effects -------------------------------------


async def test_recall_emits_audit_row_and_bumps_counter(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    audit_id = await _seed_episode(
        engine, episodes, summary="x", embedding=[1.0, 0.0, 0.0, 0.0], age_days=2
    )
    recaller = EpisodeRecaller(
        episodes,
        _FakeEmbedder([[1.0, 0.0, 0.0, 0.0]]),
        audit,
        top_k=1,
    )
    surfaced = await recaller.recall("query", decision_id="dec-1")
    assert len(surfaced) == 1

    rows = await _audit_events(engine, "memory.episode.recalled")
    assert len(rows) == 1
    payload = rows[0]["payload"]
    assert payload["audit_log_id"] == audit_id
    assert payload["decision_id"] == "dec-1"
    assert payload["cosine"] == pytest.approx(1.0)
    assert 0.0 < payload["freshness"] <= 1.0
    assert payload["recall_weight"] == pytest.approx(1.0)
    assert payload["score"] == pytest.approx(payload["freshness"])

    # Counter was bumped on the surfaced episode.
    episode = await episodes.get_by_audit_id(audit_id)
    assert episode is not None
    assert episode.recall_count == 1
    assert episode.last_recalled_at is not None


async def test_recall_does_not_audit_or_bump_when_nothing_surfaced(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    audit_id = await _seed_episode(
        engine, episodes, summary="orthogonal", embedding=[0.0, 1.0, 0.0, 0.0]
    )
    recaller = EpisodeRecaller(
        episodes,
        _FakeEmbedder([[1.0, 0.0, 0.0, 0.0]]),
        audit,
        similarity_threshold=0.45,
    )
    assert await recaller.recall("query") == []
    assert await _audit_events(engine, "memory.episode.recalled") == []
    episode = await episodes.get_by_audit_id(audit_id)
    assert episode is not None
    assert episode.recall_count == 0
