"""Tests for v1.9 fact importance ranking (ADR-0034 §4)."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import personal_facts
from caesar.memory.facts import (
    DEFAULT_FACTS_EDIT_WEIGHT_SCALE,
    DEFAULT_FACTS_HALFLIFE_DAYS,
    Fact,
    FactsStore,
    RankedFact,
    compute_fact_importance,
)


def _fact(
    *,
    key: str = "k",
    value: str = "v",
    confidence: float = 1.0,
    age_days: float = 0.0,
    now: datetime | None = None,
) -> Fact:
    reference = now or datetime.now(UTC)
    return Fact(
        id=1,
        key=key,
        value=value,
        confidence=confidence,
        first_seen_at=reference - timedelta(days=age_days),
        last_confirmed_at=reference - timedelta(days=age_days),
        source_audit_id=None,
    )


@pytest.fixture
async def audit(engine: AsyncEngine) -> AsyncIterator[AuditLogger]:
    yield AuditLogger(engine, max_string_chars=4096)


@pytest.fixture
async def store(engine: AsyncEngine, audit: AuditLogger) -> AsyncIterator[FactsStore]:
    yield FactsStore(engine, audit)


# --- compute_fact_importance: pure helper ------------------------------


def test_importance_fresh_perfect_confidence_no_edits_is_one() -> None:
    """The canonical reference: just-confirmed, perfect confidence, no edits."""

    now = datetime.now(UTC)
    out = compute_fact_importance(_fact(now=now), edit_count=0, now=now)
    assert out.importance == pytest.approx(1.0)
    assert out.freshness == pytest.approx(1.0)
    assert out.edit_weight == pytest.approx(1.0)


def test_importance_decays_with_age() -> None:
    """At age = halflife, freshness is 1/e (~0.368). Importance follows."""

    now = datetime.now(UTC)
    out = compute_fact_importance(
        _fact(age_days=60.0, now=now),
        edit_count=0,
        now=now,
        halflife_days=60.0,
    )
    assert out.freshness == pytest.approx(math.exp(-1), rel=1e-6)
    assert out.importance == pytest.approx(math.exp(-1), rel=1e-6)


def test_importance_scales_with_confidence() -> None:
    now = datetime.now(UTC)
    high = compute_fact_importance(_fact(confidence=0.9, now=now), edit_count=0, now=now)
    low = compute_fact_importance(_fact(confidence=0.3, now=now), edit_count=0, now=now)
    assert high.importance == pytest.approx(0.9)
    assert low.importance == pytest.approx(0.3)


def test_importance_edits_boost_above_one() -> None:
    """A heavily-edited fact can outrank a fresher, lower-confidence one."""

    now = datetime.now(UTC)
    out = compute_fact_importance(_fact(now=now), edit_count=4, now=now, edit_weight_scale=0.5)
    assert out.edit_weight == pytest.approx(1.0 + 0.5 * 4)
    assert out.importance == pytest.approx(3.0)
    assert out.edit_count == 4


def test_importance_clamps_negative_edit_count() -> None:
    now = datetime.now(UTC)
    out = compute_fact_importance(_fact(now=now), edit_count=-5, now=now)
    assert out.edit_weight == pytest.approx(1.0)


def test_importance_clamps_future_timestamp_to_zero_age() -> None:
    """Clock skew: a fact "confirmed in the future" gets max freshness."""

    now = datetime.now(UTC)
    fact = _fact(now=now)
    object.__setattr__(fact, "last_confirmed_at", now + timedelta(days=2))
    out = compute_fact_importance(fact, edit_count=0, now=now)
    assert out.freshness == pytest.approx(1.0)


def test_importance_coerces_naive_last_confirmed() -> None:
    """SQLite naive datetimes shouldn't crash the helper."""

    now = datetime.now(UTC)
    naive_when = (now - timedelta(days=30)).replace(tzinfo=None)
    fact = _fact(now=now)
    object.__setattr__(fact, "last_confirmed_at", naive_when)
    out = compute_fact_importance(fact, edit_count=0, now=now, halflife_days=30.0)
    # Same as the tz-aware path: age=30d, halflife=30d, freshness=1/e.
    assert out.freshness == pytest.approx(math.exp(-1), rel=1e-6)


# --- FactsStore.list_ranked -------------------------------------------


async def test_list_ranked_empty_store(store: FactsStore) -> None:
    assert await store.list_ranked() == []


async def test_list_ranked_sorts_by_importance(engine: AsyncEngine, store: FactsStore) -> None:
    """Two facts at the same instant: higher confidence ranks higher."""

    await store.upsert(key="strong", value="x", confidence=0.95)
    await store.upsert(key="weak", value="y", confidence=0.2)
    ranked = await store.list_ranked()
    assert [r.fact.key for r in ranked] == ["strong", "weak"]
    assert all(isinstance(r, RankedFact) for r in ranked)
    # Importance ~= confidence at zero age.
    assert ranked[0].importance > ranked[1].importance


async def test_list_ranked_freshness_beats_stale(engine: AsyncEngine, store: FactsStore) -> None:
    """A fresh fact outranks an old one of equal confidence."""

    await store.upsert(key="fresh", value="x", confidence=0.8)
    await store.upsert(key="old", value="y", confidence=0.8)

    # Backdate "old" so freshness gap dominates.
    async with engine.begin() as conn:
        old_when = datetime.now(UTC) - timedelta(days=200)
        await conn.execute(
            update(personal_facts)
            .where(personal_facts.c.key == "old")
            .values(last_confirmed_at=old_when, first_seen_at=old_when)
        )

    ranked = await store.list_ranked()
    assert [r.fact.key for r in ranked] == ["fresh", "old"]
    # Verify the breakdown: freshness drops, importance follows.
    fresh, old = ranked
    assert fresh.freshness > old.freshness
    assert old.freshness < 0.2  # 200d at default 60d halflife is ~exp(-3.33) ~ 0.036


async def test_list_ranked_counts_user_edits_per_key(
    engine: AsyncEngine, store: FactsStore
) -> None:
    """Operator edits boost importance; only edits for *that* key count."""

    await store.upsert(key="edited", value="initial", confidence=0.5)
    await store.upsert(key="ignored", value="initial", confidence=0.5)
    # Three operator edits on the first key, none on the second.
    for new_value in ("v1", "v2", "v3"):
        await store.user_edit(key="edited", value=new_value, confidence=0.5)

    ranked = await store.list_ranked()
    by_key = {r.fact.key: r for r in ranked}
    assert by_key["edited"].edit_count == 3
    assert by_key["ignored"].edit_count == 0
    # Edit weight: 1.0 + 0.5 * 3 = 2.5; importance: ~2.5 * 0.5 = 1.25
    assert by_key["edited"].edit_weight == pytest.approx(2.5)
    assert by_key["edited"].importance > by_key["ignored"].importance


async def test_list_ranked_uses_store_settings(engine: AsyncEngine, audit: AuditLogger) -> None:
    """Constructor knobs flow through to the score."""

    store = FactsStore(engine, audit, halflife_days=10.0, edit_weight_scale=2.0)
    await store.upsert(key="k", value="v", confidence=1.0)
    await store.user_edit(key="k", value="v2", confidence=1.0)

    ranked = await store.list_ranked()
    assert len(ranked) == 1
    # 1 edit + scale 2.0 -> edit_weight = 3.0
    assert ranked[0].edit_weight == pytest.approx(3.0)


def test_default_constants_match_adr() -> None:
    """The module defaults are the ADR-0034 §7 numbers."""

    assert DEFAULT_FACTS_HALFLIFE_DAYS == 60.0
    assert DEFAULT_FACTS_EDIT_WEIGHT_SCALE == 0.5
