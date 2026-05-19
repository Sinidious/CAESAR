"""Load and validate the YAML allow-list (ADR-0013, SR-005 fu).

The policy schema is intentionally small. A v1 rules file lists which
HA services Praetor may invoke, optionally constraining the
parameters each service may carry.

Two YAML shapes are accepted under ``allowed_services``:

1. **Bare string** — fully permissive. ``light.turn_on`` allows any
   parameters. Equivalent to ``{service: light.turn_on}``.
2. **Object** — pins any combination of:

   - ``target.entity_id`` — list of entity IDs the call may target
   - ``target.device_id`` — list of HA device IDs (SR-005 fu)
   - ``target.area_id`` — list of HA area IDs (SR-005 fu)
   - ``target.label_id`` — list of HA label IDs (SR-005 fu)
   - ``target.floor_id`` — list of HA floor IDs (SR-005 fu)
   - ``data.<key>`` — list of exact-match values the call's ``data``
     for that key must be drawn from (SR-005 fu)

   Calls match a constrained rule iff **every** declared constraint
   is satisfied. A constraint with no value in the call (for
   instance, no ``data.brightness_pct``) fails any rule that pins
   that key.

Multiple entries for the same service are unioned (OR): if any
matches the call, the call is allowed.

``require_confirm`` verdicts and regex/range ``data`` constraints
are deferred — the ADR-0013 contract is allow-list-only and the
``[…]`` shape is consistent across every field. Operators who need
ranges can enumerate the discrete values they actually want.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

SERVICE_PATTERN = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
ENTITY_ID_PATTERN = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
TOOL_NAME_PATTERN = re.compile(r"^[a-z0-9_]+$")


class PolicyRulesError(RuntimeError):
    """Raised when the rules file is missing or invalid."""


class TargetConstraint(BaseModel):
    """Optional constraints on a service call's ``target`` block (SR-005 fu).

    Each field is ``None`` by default ("no constraint on this key").
    A non-None list pins the call's value for that key to a subset of
    the rule's list. ``entity_id`` values must match ``domain.entity``;
    the other id fields are opaque strings (HA generates them).
    """

    entity_id: list[str] | None = None
    device_id: list[str] | None = None
    area_id: list[str] | None = None
    label_id: list[str] | None = None
    floor_id: list[str] | None = None

    @field_validator("entity_id")
    @classmethod
    def _validate_entity_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        bad = [e for e in value if not ENTITY_ID_PATTERN.fullmatch(e)]
        if bad:
            raise ValueError(
                f"invalid entity_id values (expected 'domain.entity'): {bad!r}",
            )
        return value

    @field_validator("device_id", "area_id", "label_id", "floor_id")
    @classmethod
    def _validate_opaque_id_list(cls, value: list[str] | None) -> list[str] | None:
        """HA opaque ids are arbitrary strings — we just require non-empty."""

        if value is None:
            return value
        bad = [e for e in value if not isinstance(e, str) or not e.strip()]
        if bad:
            raise ValueError(f"id list contains empty / non-string entries: {bad!r}")
        return value

    @property
    def is_unconstrained(self) -> bool:
        """True iff no field on this constraint is set."""

        return (
            self.entity_id is None
            and self.device_id is None
            and self.area_id is None
            and self.label_id is None
            and self.floor_id is None
        )


class AllowedServiceRule(BaseModel):
    """One row of ``allowed_services`` after normalisation."""

    service: str
    target: TargetConstraint | None = None
    data: dict[str, list[Any]] | None = None

    @field_validator("service")
    @classmethod
    def _validate_service(cls, value: str) -> str:
        if not SERVICE_PATTERN.fullmatch(value):
            raise ValueError(
                f"invalid service identifier (expected 'domain.service'): {value!r}",
            )
        return value

    @field_validator("data")
    @classmethod
    def _validate_data(cls, value: dict[str, list[Any]] | None) -> dict[str, list[Any]] | None:
        """Every value must be a non-empty list — that's the shape the
        matcher relies on. Empty lists are nonsense ("no value permitted")
        and almost always a YAML typo."""

        if value is None:
            return value
        bad_keys: list[str] = []
        for k, v in value.items():
            if not isinstance(v, list) or len(v) == 0:
                bad_keys.append(k)
        if bad_keys:
            raise ValueError(
                "data constraint values must be non-empty lists "
                f"(got non-list / empty for: {bad_keys!r})"
            )
        return value

    @property
    def is_permissive(self) -> bool:
        """True if the rule places no parameter constraints on the call."""

        target_unconstrained = self.target is None or self.target.is_unconstrained
        return target_unconstrained and self.data is None


class AllowedToolRule(BaseModel):
    """One row of ``allowed_tools`` after normalisation (ADR-0028).

    Bare entries (``- tool: calculator``) allow any input. The
    optional ``input`` block carries tool-specific constraints; the
    YAML loader passes it through as a free-form dict and the
    matcher for that tool decides what each key means.
    """

    tool: str
    input: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tool")
    @classmethod
    def _validate_tool(cls, value: str) -> str:
        if not TOOL_NAME_PATTERN.fullmatch(value):
            raise ValueError(
                f"invalid tool name (expected snake_case identifier): {value!r}",
            )
        return value


class RulesConfig(BaseModel):
    """Parsed shape of the policy YAML."""

    version: Annotated[int, Field(ge=1, le=1)]
    allowed_services: list[AllowedServiceRule] = Field(default_factory=list)
    allowed_tools: list[AllowedToolRule] = Field(default_factory=list)

    @field_validator("allowed_services", mode="before")
    @classmethod
    def _normalise_entries(cls, value: Any) -> Any:
        """Accept bare strings or mappings; emit a uniform list of dicts."""

        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("allowed_services must be a list")
        normalised: list[Any] = []
        for entry in value:
            if isinstance(entry, str):
                normalised.append({"service": entry})
            elif isinstance(entry, dict | AllowedServiceRule):
                normalised.append(entry)
            else:
                raise ValueError(
                    f"unsupported allow-list entry (expected str or mapping): {entry!r}",
                )
        return normalised

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def _normalise_tool_entries(cls, value: Any) -> Any:
        """Accept ``- tool: name`` mappings or bare strings.

        Bare-string entries (``- calculator``) shorthand for
        ``{tool: calculator}`` with no input constraints.
        """

        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("allowed_tools must be a list")
        normalised: list[Any] = []
        for entry in value:
            if isinstance(entry, str):
                normalised.append({"tool": entry})
            elif isinstance(entry, dict | AllowedToolRule):
                normalised.append(entry)
            else:
                raise ValueError(
                    f"unsupported allowed_tools entry (expected str or mapping): {entry!r}",
                )
        return normalised


def load_rules(path: Path) -> RulesConfig:
    """Read and validate a rules YAML file.

    Raises :class:`PolicyRulesError` if the file is missing, isn't a
    mapping at the top level, or fails schema validation.
    """

    if not path.is_file():
        raise PolicyRulesError(f"policy rules file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PolicyRulesError(f"policy rules YAML parse error in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PolicyRulesError(
            f"policy rules root must be a mapping; got {type(raw).__name__} in {path}"
        )
    try:
        return RulesConfig.model_validate(raw)
    except ValidationError as exc:
        raise PolicyRulesError(f"policy rules schema error in {path}: {exc}") from exc
