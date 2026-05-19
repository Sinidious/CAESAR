"""Allow-list policy backed by the YAML rules file (ADR-0013, ADR-0028).

For ``ServiceCall`` calls (HA's existing shape), the policy is allowed
iff some rule in ``allowed_services`` both names ``"{domain}.{service}"``
and (when constrained) covers the call's ``target.entity_id`` (SR-005).

For non-HA tool calls (``GenericToolCall``, ADR-0028), the policy is
allowed iff some rule in ``allowed_tools`` names the tool id. Per-tool
input constraints are checked by tool-specific matchers in
:func:`_input_matches`; an unknown tool id surfaces as denied with the
same shape as the service path.

Multiple rules for the same id are unioned: the first match wins. The
matched identifier is reported as the firing rule so operators can
trace decisions in the audit log.
"""

from __future__ import annotations

from typing import Any

from caesar.ha.models import ServiceCall
from caesar.policy.engine import (
    GenericToolCall,
    PolicyDecision,
    ToolCall,
    tool_id,
)
from caesar.policy.yaml_loader import (
    AllowedServiceRule,
    AllowedToolRule,
    RulesConfig,
)


def _call_target_field(call: ServiceCall, key: str) -> list[str] | None:
    """Normalise the call's ``target.<key>`` to a list, or ``None``.

    HA accepts either a single string or a list for any target field;
    we normalise to a list so the matcher has one shape to compare.
    """

    if call.target is None:
        return None
    raw = call.target.get(key)
    if raw is None:
        return None
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [e for e in raw if isinstance(e, str)]
    return None


# Public name preserved for callers; same shape as the generalised helper.
def _call_entity_ids(call: ServiceCall) -> list[str] | None:
    return _call_target_field(call, "entity_id")


_TARGET_FIELDS: tuple[str, ...] = (
    "entity_id",
    "device_id",
    "area_id",
    "label_id",
    "floor_id",
)


def _summarise_call_params(call: ServiceCall) -> str:
    """Render the call's target + data shape into a short denial reason.

    Operators reading the audit log see what they actually called with —
    "target.entity_id ['light.bedroom']" — rather than a generic
    "call parameters didn't match" miss.
    """

    parts: list[str] = []
    if call.target is not None:
        for field in _TARGET_FIELDS:
            values = _call_target_field(call, field)
            if values is not None:
                parts.append(f"target.{field}={values!r}")
    if call.data:
        parts.append(f"data={call.data!r}")
    return ", ".join(parts) if parts else "no parameters"


def _service_rule_match(rule: AllowedServiceRule, call: ServiceCall) -> str | None:
    """Return a human-readable reason string when ``call`` satisfies every
    constraint declared on ``rule``; ``None`` if any constraint fails.

    The returned reason is consumed by the policy decision to
    explain *why* a rule fired — operators see "matches entity_id +
    data.brightness_pct" rather than a generic "allowed".
    """

    matched_parts: list[str] = []

    if rule.target is not None:
        for field in _TARGET_FIELDS:
            permitted = getattr(rule.target, field)
            if permitted is None:
                continue
            call_values = _call_target_field(call, field)
            if call_values is None:
                return None  # rule pins this field but call didn't carry it
            permitted_set = set(permitted)
            if not all(v in permitted_set for v in call_values):
                return None
            matched_parts.append(f"target.{field} {call_values!r}")

    if rule.data is not None:
        call_data: dict[str, Any] = call.data or {}
        for key, permitted_values in rule.data.items():
            if key not in call_data:
                return None  # rule pins this data key but call didn't carry it
            if call_data[key] not in permitted_values:
                return None
            matched_parts.append(f"data.{key} {call_data[key]!r}")

    if not matched_parts:
        # No constraints fired — caller's ``is_permissive`` check should
        # have handled this. Defensive return so the matcher contract
        # stays "None == reject, str == accept with this explanation".
        return "no constraints"

    return ", ".join(matched_parts) + " matches the rule"


def _domain_allowlist_matches(rule_input: dict[str, Any], call_input: dict[str, Any]) -> bool:
    """``domain_allowlist`` matcher.

    Used by ``web_search`` and similar URL-returning tools (ADR-0028).
    When the rule specifies ``domain_allowlist``, the call's
    ``domain`` (if present) must be in the rule's list. When the call
    doesn't reference a domain, the rule is irrelevant and passes
    through.
    """

    allow = rule_input.get("domain_allowlist")
    if not allow:
        return True
    requested = call_input.get("domain")
    if requested is None:
        return True
    return requested in allow


def _input_matches(rule: AllowedToolRule, call: GenericToolCall) -> bool:
    """Per-tool constraint matcher.

    For v1.3 we ship one generic constraint key (``domain_allowlist``)
    used by the web-search worker. New tools register their own
    matcher by adding a branch here; the YAML passes constraint
    blobs through unchanged so a tool's matcher can interpret them.
    """

    if not rule.input:
        return True  # bare entry — fully permissive
    return _domain_allowlist_matches(rule.input, call.input)


class AllowlistPolicy:
    """Policy that only allows tool invocations on a configured allow-list."""

    def __init__(self, rules: RulesConfig) -> None:
        self._rules = rules
        self._services_by_id: dict[str, list[AllowedServiceRule]] = {}
        for rule in rules.allowed_services:
            self._services_by_id.setdefault(rule.service, []).append(rule)
        self._tools_by_id: dict[str, list[AllowedToolRule]] = {}
        for trule in rules.allowed_tools:
            self._tools_by_id.setdefault(trule.tool, []).append(trule)

    @property
    def allowed_services(self) -> frozenset[str]:
        """Set of service identifiers that have *some* allow rule."""

        return frozenset(self._services_by_id.keys())

    @property
    def allowed_tools(self) -> frozenset[str]:
        """Set of tool identifiers that have *some* allow rule (ADR-0028)."""

        return frozenset(self._tools_by_id.keys())

    def evaluate(self, call: ToolCall) -> PolicyDecision:
        if isinstance(call, ServiceCall):
            return self._evaluate_service(call)
        return self._evaluate_tool(call)

    # -- ServiceCall path (existing HA semantics + SR-005 fu) -------------

    def _evaluate_service(self, call: ServiceCall) -> PolicyDecision:
        identifier = f"{call.domain}.{call.service}"
        candidates = self._services_by_id.get(identifier)
        if not candidates:
            return PolicyDecision(
                allowed=False,
                reason=(
                    f"{identifier} is not on the allow-list. "
                    "Add it to CAESAR_POLICY__RULES_PATH to enable."
                ),
                rule=None,
            )

        constrained_rules: list[AllowedServiceRule] = []
        for rule in candidates:
            if rule.is_permissive:
                return PolicyDecision(
                    allowed=True,
                    reason=f"{identifier} is on the allow-list.",
                    rule=identifier,
                )
            constrained_rules.append(rule)

        # Backwards-compat reason: when every constrained rule pins
        # ``entity_id`` (the v1.x shape) and the call didn't carry one,
        # surface the original "requires target.entity_id" reason so
        # existing operators see the same diagnostic.
        if _call_target_field(call, "entity_id") is None and all(
            r.target is not None
            and r.target.entity_id is not None
            and r.data is None
            and all(getattr(r.target, f) is None for f in _TARGET_FIELDS if f != "entity_id")
            for r in constrained_rules
        ):
            return PolicyDecision(
                allowed=False,
                reason=(f"{identifier} requires target.entity_id; call did not provide one."),
                rule=None,
            )

        for rule in constrained_rules:
            match_reason = _service_rule_match(rule, call)
            if match_reason is None:
                continue  # rule rejected this call; try the next one
            return PolicyDecision(
                allowed=True,
                reason=f"{identifier} is on the allow-list and {match_reason}.",
                rule=identifier,
            )

        # Denial: include enough of the call's actual parameters that
        # an operator reading the audit log knows *what* didn't match.
        details = _summarise_call_params(call)
        return PolicyDecision(
            allowed=False,
            reason=(
                f"{identifier} denied: call parameters ({details}) are not "
                "covered by any allow-list rule for this service."
            ),
            rule=None,
        )

    # -- GenericToolCall path (ADR-0028) ------------------------------------

    def _evaluate_tool(self, call: GenericToolCall) -> PolicyDecision:
        identifier = tool_id(call)
        candidates = self._tools_by_id.get(identifier)
        if not candidates:
            return PolicyDecision(
                allowed=False,
                reason=(
                    f"tool {identifier!r} is not on the allow-list. "
                    "Add it to CAESAR_POLICY__RULES_PATH (allowed_tools) to enable."
                ),
                rule=None,
            )

        for rule in candidates:
            if _input_matches(rule, call):
                return PolicyDecision(
                    allowed=True,
                    reason=f"tool {identifier!r} is on the allow-list.",
                    rule=identifier,
                )

        return PolicyDecision(
            allowed=False,
            reason=(
                f"tool {identifier!r} denied: input {call.input!r} does not "
                "satisfy any allow-list rule for this tool."
            ),
            rule=None,
        )
