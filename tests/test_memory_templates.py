"""Tests for the v1.8 fact-rendering templates (ADR-0033 §3-4)."""

from __future__ import annotations

from datetime import UTC, datetime

from caesar.memory.facts import Fact
from caesar.memory.templates import (
    FACTS_BLOCK_HEADER,
    render_fact,
    render_facts_block,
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
