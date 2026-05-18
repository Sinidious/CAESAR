"""Natural-language rendering for personal facts (ADR-0033, v1.8).

The :data:`personal_facts` table stores ``{key, value}`` pairs. Raw
key/value reads like a database row; the brain needs sentences. This
module turns the stored rows into natural-language sentences via a
small template registry, then assembles a capped block suitable for
injection into the system prompt.

Templates support two shapes:

- **Exact match**: ``"dog.name"`` → ``"Your dog's name is {value}."``
- **Wildcard prefix**: ``"preference.*"`` → ``"You prefer {value}."``
  Matches any key starting with ``preference.``.

A built-in fallback renders unknown keys as ``"{key}: {value}"`` so
the brain still gets the data even when a template is missing.
Operators rarely need to extend the registry — the fallback is good
enough for most homelab patterns.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from caesar.memory.facts import Fact

# Conservative default; ADR-0033 §3 caps at 30 facts / 2048 chars.
DEFAULT_MAX_FACTS = 30
DEFAULT_MAX_CHARS = 2048

FACTS_BLOCK_HEADER = "What you've told me:"


@dataclass(frozen=True, slots=True)
class _Template:
    """One entry in the template registry."""

    pattern: str
    sentence: str  # ``{value}`` is substituted; ``{key}`` is also available.
    wildcard: bool  # True iff ``pattern`` ends with ``.*``.

    def matches(self, key: str) -> bool:
        if self.wildcard:
            prefix = self.pattern[:-2]  # strip ".*"
            return key == prefix or key.startswith(prefix + ".")
        return key == self.pattern


def _t(pattern: str, sentence: str) -> _Template:
    return _Template(
        pattern=pattern,
        sentence=sentence,
        wildcard=pattern.endswith(".*"),
    )


# Templates are tried in order; first match wins. Wildcards live at the
# end of each namespace so an exact ``preference.coffee`` beats the
# wildcard ``preference.*``.
TEMPLATES: tuple[_Template, ...] = (
    # Household
    _t("dog.name", "Your dog's name is {value}."),
    _t("cat.name", "Your cat's name is {value}."),
    _t("pet.*", "You have a pet: {value}."),
    _t("spouse.name", "Your spouse's name is {value}."),
    _t("partner.name", "Your partner's name is {value}."),
    _t("child.name", "One of your children's names is {value}."),
    _t("family.*", "Family: {value}."),
    # Location
    _t("address.city", "You live in {value}."),
    _t("address.country", "You live in {value}."),
    _t("address.*", "Your address: {value}."),
    _t("location.*", "Your location: {value}."),
    # Schedule / routine
    _t("schedule.work_hours", "Your work hours are {value}."),
    _t("schedule.*", "Your schedule: {value}."),
    _t("routine.*", "Your routine: {value}."),
    # Preferences
    _t("preference.*", "You prefer {value}."),
    _t("likes.*", "You like {value}."),
    _t("dislikes.*", "You dislike {value}."),
    # Work
    _t("work.role", "You work as {value}."),
    _t("work.employer", "You work at {value}."),
    _t("work.*", "Work: {value}."),
    # Devices / homelab
    _t("device.*", "Device: {value}."),
    _t("home.*", "About your home: {value}."),
)


def render_fact(fact: Fact) -> str:
    """Render one fact as a single natural-language sentence."""

    for template in TEMPLATES:
        if template.matches(fact.key):
            return template.sentence.format(key=fact.key, value=fact.value)
    return f"{fact.key}: {fact.value}"


def render_facts_block(
    facts: Iterable[Fact],
    *,
    max_facts: int = DEFAULT_MAX_FACTS,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str | None:
    """Render an iterable of facts as a capped, brain-ready block.

    ``facts`` should already be ordered by ``last_confirmed_at DESC``
    (the order :meth:`caesar.memory.facts.FactsStore.list_all` returns)
    so the freshest facts win when the cap kicks in.

    Returns ``None`` when there are no facts — callers can pass the
    result directly into ``compose_system_prompt(..., facts_block=...)``
    without a None-check, and a missing block means the prompt skips
    the section entirely.
    """

    if max_facts <= 0 or max_chars <= 0:
        return None

    sentences: list[str] = []
    char_budget = max_chars - len(FACTS_BLOCK_HEADER) - 1  # one newline
    for fact in facts:
        if len(sentences) >= max_facts:
            break
        sentence = render_fact(fact)
        # Account for the "  - " bullet prefix + trailing newline.
        cost = len(sentence) + 5
        if cost > char_budget:
            break
        sentences.append(sentence)
        char_budget -= cost

    if not sentences:
        return None

    body = "\n".join(f"  - {s}" for s in sentences)
    return f"{FACTS_BLOCK_HEADER}\n{body}"
