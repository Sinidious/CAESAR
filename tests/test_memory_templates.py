"""Tests for the v1.8 fact-rendering templates (ADR-0033 §3-4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from caesar.memory.episodes import Episode
from caesar.memory.facts import Fact
from caesar.memory.templates import (
    EPISODES_BLOCK_HEADER,
    FACTS_BLOCK_HEADER,
    _relative_time,
    render_episodes_block,
    render_fact,
    render_facts_block,
)


def _episode(
    *,
    summary: str,
    age_days: float = 1.0,
    recall_count: int = 0,
    now: datetime | None = None,
) -> Episode:
    reference = now or datetime.now(UTC)
    return Episode(
        id=1,
        audit_log_id=1,
        summary=summary,
        embedding=[0.1],
        model="m",
        created_at=reference - timedelta(days=age_days),
        last_recalled_at=None,
        recall_count=recall_count,
    )


def _fact(
    key: str,
    value: str,
    *,
    confidence: float = 1.0,
    confirmed: datetime | None = None,
) -> Fact:
    now = confirmed or datetime.now(UTC)
    return Fact(
        id=1,
        key=key,
        value=value,
        confidence=confidence,
        first_seen_at=now,
        last_confirmed_at=now,
        source_audit_id=None,
    )


# --- render_fact: known templates -------------------------------------


def test_render_fact_exact_match_dog_name() -> None:
    assert render_fact(_fact("dog.name", "Beans")) == "Your dog's name is Beans."


def test_render_fact_exact_match_spouse_name() -> None:
    assert render_fact(_fact("spouse.name", "Alice")) == "Your spouse's name is Alice."


def test_render_fact_wildcard_preference() -> None:
    """preference.* should catch any preference.X key."""

    assert render_fact(_fact("preference.coffee", "black")) == "You prefer black."
    assert render_fact(_fact("preference.weather", "cloudy")) == "You prefer cloudy."


def test_render_fact_wildcard_pet() -> None:
    assert render_fact(_fact("pet.bird", "Robin")) == "You have a pet: Robin."


def test_render_fact_exact_beats_wildcard() -> None:
    """preference.coffee should hit ``preference.*`` since no exact entry exists.

    But dog.name (exact) must beat any conceivable wildcard ahead of it.
    """

    # Coffee hits preference.*
    assert render_fact(_fact("preference.coffee", "black")) == "You prefer black."
    # dog.name is exact — would also pass if pet.* came first.
    assert render_fact(_fact("dog.name", "Beans")) == "Your dog's name is Beans."


# --- render_fact: fallback --------------------------------------------


def test_render_fact_fallback_for_unknown_key() -> None:
    assert render_fact(_fact("custom.weird.thing", "value")) == "custom.weird.thing: value"


# --- render_facts_block: shape ----------------------------------------


def test_render_facts_block_empty_returns_none() -> None:
    assert render_facts_block([]) is None


def test_render_facts_block_includes_header_and_bullets() -> None:
    facts = [_fact("dog.name", "Beans"), _fact("spouse.name", "Alice")]
    out = render_facts_block(facts)
    assert out is not None
    assert out.startswith(FACTS_BLOCK_HEADER)
    assert "  - Your dog's name is Beans." in out
    assert "  - Your spouse's name is Alice." in out


def test_render_facts_block_preserves_input_order() -> None:
    """Caller is responsible for ordering (FactsStore returns DESC by
    last_confirmed_at). The renderer just preserves what it's given."""

    facts = [_fact("dog.name", "Beans"), _fact("spouse.name", "Alice")]
    out = render_facts_block(facts)
    assert out is not None
    dog_idx = out.index("Beans")
    spouse_idx = out.index("Alice")
    assert dog_idx < spouse_idx


# --- render_facts_block: caps -----------------------------------------


def test_render_facts_block_caps_at_max_facts() -> None:
    facts = [_fact(f"key{i}", f"v{i}") for i in range(50)]
    out = render_facts_block(facts, max_facts=5)
    assert out is not None
    # Five sentences plus the header = 6 lines.
    assert out.count("  - ") == 5


def test_render_facts_block_caps_at_max_chars() -> None:
    """A tight char budget cuts the block short before the fact count cap."""

    facts = [_fact(f"k{i}", "x" * 100) for i in range(10)]
    out = render_facts_block(facts, max_facts=100, max_chars=300)
    assert out is not None
    assert len(out) <= 300


def test_render_facts_block_returns_none_when_max_facts_zero() -> None:
    facts = [_fact("dog.name", "Beans")]
    assert render_facts_block(facts, max_facts=0) is None


def test_render_facts_block_returns_none_when_max_chars_zero() -> None:
    facts = [_fact("dog.name", "Beans")]
    assert render_facts_block(facts, max_chars=0) is None


def test_render_facts_block_returns_none_when_nothing_fits() -> None:
    """A char budget smaller than the first sentence yields None."""

    facts = [_fact("preference.something_very_long", "a" * 200)]
    # Header alone is ~21 chars; one bullet costs at least the sentence + 5.
    assert render_facts_block(facts, max_chars=30) is None


# --- _relative_time (v1.9) --------------------------------------------


def test_relative_time_just_now() -> None:
    now = datetime.now(UTC)
    assert _relative_time(now, now=now) == "just now"


def test_relative_time_minutes_and_hours() -> None:
    now = datetime.now(UTC)
    assert _relative_time(now - timedelta(minutes=1), now=now) == "1 minute ago"
    assert _relative_time(now - timedelta(minutes=45), now=now) == "45 minutes ago"
    assert _relative_time(now - timedelta(hours=1), now=now) == "1 hour ago"
    assert _relative_time(now - timedelta(hours=5), now=now) == "5 hours ago"


def test_relative_time_days_to_year() -> None:
    now = datetime.now(UTC)
    assert _relative_time(now - timedelta(days=1), now=now) == "yesterday"
    assert _relative_time(now - timedelta(days=3), now=now) == "3 days ago"
    assert _relative_time(now - timedelta(days=8), now=now) == "last week"
    assert _relative_time(now - timedelta(days=21), now=now) == "3 weeks ago"
    assert _relative_time(now - timedelta(days=90), now=now) == "3 months ago"
    assert _relative_time(now - timedelta(days=400), now=now) == "1 year ago"
    assert _relative_time(now - timedelta(days=800), now=now) == "2 years ago"


def test_relative_time_clamps_future_to_just_now() -> None:
    """Clock skew shouldn't render '-5 minutes ago'."""

    now = datetime.now(UTC)
    assert _relative_time(now + timedelta(minutes=5), now=now) == "just now"


# --- render_episodes_block (v1.9) --------------------------------------


def test_render_episodes_block_empty_input_returns_none() -> None:
    assert render_episodes_block([]) is None


def test_render_episodes_block_renders_header_and_bullets() -> None:
    now = datetime.now(UTC)
    episodes = [
        _episode(summary="We talked about Portugal.", age_days=2, now=now),
        _episode(summary="We talked about coffee.", age_days=10, now=now),
    ]
    out = render_episodes_block(episodes, now=now)
    assert out is not None
    assert out.startswith(EPISODES_BLOCK_HEADER)
    assert "Portugal" in out
    assert "coffee" in out
    # Relative phrasing comes from _relative_time, not raw timestamps.
    assert "2 days ago" in out
    assert "last week" in out


def test_render_episodes_block_respects_max_chars() -> None:
    """Long summaries past the budget drop off; what fits, fits."""

    now = datetime.now(UTC)
    episodes = [
        _episode(summary="Short one.", age_days=1, now=now),
        _episode(summary="L" + "o" * 500 + "ng one.", age_days=1, now=now),
    ]
    out = render_episodes_block(episodes, now=now, max_chars=200)
    assert out is not None
    assert "Short one." in out
    assert "Long" not in out


def test_render_episodes_block_returns_none_when_max_chars_zero() -> None:
    now = datetime.now(UTC)
    episodes = [_episode(summary="x", age_days=1, now=now)]
    assert render_episodes_block(episodes, now=now, max_chars=0) is None


def test_render_episodes_block_returns_none_when_nothing_fits() -> None:
    """When every candidate is larger than the budget, return None."""

    now = datetime.now(UTC)
    episodes = [_episode(summary="L" + "o" * 500 + "ng one.", age_days=1, now=now)]
    assert render_episodes_block(episodes, now=now, max_chars=40) is None
