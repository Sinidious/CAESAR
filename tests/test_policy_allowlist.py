from __future__ import annotations

from caesar.ha.models import ServiceCall
from caesar.policy.allowlist import AllowlistPolicy
from caesar.policy.yaml_loader import (
    AllowedServiceRule,
    RulesConfig,
    TargetConstraint,
)


def _rules(*entries: str | AllowedServiceRule) -> RulesConfig:
    """Build a RulesConfig from a mixed list of bare strings + rule objects.

    The ``allowed_services`` field has a ``mode="before"`` normaliser
    that accepts strings; the cast is purely to placate mypy's view of
    the declared list element type.
    """

    return RulesConfig.model_validate(
        {"version": 1, "allowed_services": list(entries)},
    )


# --- backward-compatible "bare string" rules ---------------------------------


def test_allows_listed_service() -> None:
    policy = AllowlistPolicy(_rules("light.turn_on"))
    decision = policy.evaluate(ServiceCall(domain="light", service="turn_on"))
    assert decision.allowed is True
    assert decision.rule == "light.turn_on"
    assert "allow-list" in decision.reason


def test_denies_unlisted_service() -> None:
    policy = AllowlistPolicy(_rules("light.turn_on"))
    decision = policy.evaluate(ServiceCall(domain="lock", service="unlock"))
    assert decision.allowed is False
    assert decision.rule is None
    assert "not on the allow-list" in decision.reason


def test_allowed_services_property_lists_distinct_service_ids() -> None:
    policy = AllowlistPolicy(_rules("light.turn_on", "switch.toggle"))
    assert policy.allowed_services == frozenset({"light.turn_on", "switch.toggle"})


def test_empty_allow_list_denies_everything() -> None:
    policy = AllowlistPolicy(_rules())
    decision = policy.evaluate(ServiceCall(domain="light", service="turn_on"))
    assert decision.allowed is False


def test_bare_string_rule_allows_any_target() -> None:
    """Bare strings are fully permissive; target.entity_id is unchecked."""

    policy = AllowlistPolicy(_rules("light.turn_on"))
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.anything"},
        )
    )
    assert decision.allowed is True


# --- SR-005: parameter-level (entity_id) constraints -------------------------


def _entity_rule(service: str, entity_ids: list[str]) -> AllowedServiceRule:
    return AllowedServiceRule(
        service=service,
        target=TargetConstraint(entity_id=entity_ids),
    )


def test_constrained_rule_allows_matching_single_entity() -> None:
    policy = AllowlistPolicy(_rules(_entity_rule("light.turn_on", ["light.kitchen"])))
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
        )
    )
    assert decision.allowed is True
    assert decision.rule == "light.turn_on"
    assert "light.kitchen" in decision.reason


def test_constrained_rule_denies_non_matching_entity() -> None:
    policy = AllowlistPolicy(_rules(_entity_rule("light.turn_on", ["light.kitchen"])))
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.bedroom"},
        )
    )
    assert decision.allowed is False
    assert decision.rule is None
    assert "light.bedroom" in decision.reason


def test_constrained_rule_handles_entity_id_list() -> None:
    """HA accepts entity_id as a list; ALL must be in the permitted set."""

    policy = AllowlistPolicy(
        _rules(_entity_rule("light.turn_on", ["light.kitchen", "light.living_room"])),
    )
    # All entities in the rule's set → allowed.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": ["light.kitchen", "light.living_room"]},
        )
    )
    assert decision.allowed is True

    # One entity outside the rule's set → denied (defends against
    # prompt-injected "turn off every light" style attacks).
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": ["light.kitchen", "light.bedroom"]},
        )
    )
    assert decision.allowed is False


def test_constrained_rule_requires_target() -> None:
    """A call with no target cannot match a constrained rule."""

    policy = AllowlistPolicy(_rules(_entity_rule("light.turn_on", ["light.kitchen"])))
    decision = policy.evaluate(ServiceCall(domain="light", service="turn_on"))
    assert decision.allowed is False
    assert "requires target.entity_id" in decision.reason


def test_multiple_rules_for_same_service_union() -> None:
    """Two constrained rules for the same service OR together."""

    policy = AllowlistPolicy(
        _rules(
            _entity_rule("light.turn_on", ["light.kitchen"]),
            _entity_rule("light.turn_on", ["light.bedroom"]),
        ),
    )
    # Each entity matches one of the rules.
    for entity in ("light.kitchen", "light.bedroom"):
        decision = policy.evaluate(
            ServiceCall(
                domain="light",
                service="turn_on",
                target={"entity_id": entity},
            )
        )
        assert decision.allowed is True, f"{entity} should be allowed"

    # An entity in neither rule.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.attic"},
        )
    )
    assert decision.allowed is False


def test_permissive_rule_short_circuits_constrained_rule() -> None:
    """If a bare-string rule exists for the service, the call is allowed.

    Operator chose to keep the rule permissive even after adding a more
    specific entry; the permissive one wins.
    """

    policy = AllowlistPolicy(
        _rules(
            "light.turn_on",  # bare string
            _entity_rule("light.turn_on", ["light.kitchen"]),
        ),
    )
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.anywhere"},
        )
    )
    assert decision.allowed is True


# --- SR-005 fu: device_id / area_id / label_id / floor_id ----------------


def _rule_with_target(service: str, **target_kwargs: list[str]) -> AllowedServiceRule:
    return AllowedServiceRule(service=service, target=TargetConstraint(**target_kwargs))


def test_device_id_constraint_allows_match() -> None:
    policy = AllowlistPolicy(_rules(_rule_with_target("light.turn_on", device_id=["abc123"])))
    decision = policy.evaluate(
        ServiceCall(domain="light", service="turn_on", target={"device_id": "abc123"})
    )
    assert decision.allowed is True
    assert "device_id" in decision.reason


def test_device_id_constraint_denies_other() -> None:
    policy = AllowlistPolicy(_rules(_rule_with_target("light.turn_on", device_id=["abc123"])))
    decision = policy.evaluate(
        ServiceCall(domain="light", service="turn_on", target={"device_id": "different"})
    )
    assert decision.allowed is False
    assert "different" in decision.reason


def test_area_id_constraint_allows_match() -> None:
    policy = AllowlistPolicy(_rules(_rule_with_target("light.turn_on", area_id=["kitchen"])))
    decision = policy.evaluate(
        ServiceCall(domain="light", service="turn_on", target={"area_id": "kitchen"})
    )
    assert decision.allowed is True


def test_label_id_constraint_allows_match() -> None:
    policy = AllowlistPolicy(_rules(_rule_with_target("light.turn_on", label_id=["downstairs"])))
    decision = policy.evaluate(
        ServiceCall(domain="light", service="turn_on", target={"label_id": "downstairs"})
    )
    assert decision.allowed is True


def test_floor_id_constraint_allows_match() -> None:
    policy = AllowlistPolicy(_rules(_rule_with_target("light.turn_on", floor_id=["first"])))
    decision = policy.evaluate(
        ServiceCall(domain="light", service="turn_on", target={"floor_id": "first"})
    )
    assert decision.allowed is True


def test_combined_target_constraints_all_required() -> None:
    """Multi-field rule: every declared field must match for the rule to fire."""

    policy = AllowlistPolicy(
        _rules(
            _rule_with_target(
                "light.turn_on",
                entity_id=["light.kitchen"],
                area_id=["kitchen"],
            )
        )
    )
    # Both fields match -> allowed.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen", "area_id": "kitchen"},
        )
    )
    assert decision.allowed is True
    # entity_id matches but area_id doesn't -> denied.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen", "area_id": "bedroom"},
        )
    )
    assert decision.allowed is False


def test_target_constraint_denies_when_call_misses_field() -> None:
    """A rule that pins device_id denies calls that omit device_id."""

    policy = AllowlistPolicy(_rules(_rule_with_target("light.turn_on", device_id=["abc"])))
    decision = policy.evaluate(
        ServiceCall(domain="light", service="turn_on", target={"entity_id": "light.kitchen"})
    )
    assert decision.allowed is False


def test_target_field_accepts_list_form() -> None:
    """HA allows ``target.area_id`` to be a list; all elements must match."""

    policy = AllowlistPolicy(
        _rules(_rule_with_target("light.turn_on", area_id=["kitchen", "lounge"]))
    )
    # Both areas in permitted set.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"area_id": ["kitchen", "lounge"]},
        )
    )
    assert decision.allowed is True
    # One area outside.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"area_id": ["kitchen", "garage"]},
        )
    )
    assert decision.allowed is False


# --- SR-005 fu: data constraints -----------------------------------------


def test_data_constraint_allows_listed_value() -> None:
    policy = AllowlistPolicy(
        _rules(
            AllowedServiceRule(
                service="light.turn_on",
                target=TargetConstraint(entity_id=["light.kitchen"]),
                data={"brightness_pct": [50, 75, 100]},
            )
        )
    )
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"brightness_pct": 75},
        )
    )
    assert decision.allowed is True
    assert "brightness_pct" in decision.reason


def test_data_constraint_denies_unlisted_value() -> None:
    policy = AllowlistPolicy(
        _rules(
            AllowedServiceRule(
                service="light.turn_on",
                target=TargetConstraint(entity_id=["light.kitchen"]),
                data={"brightness_pct": [50, 75, 100]},
            )
        )
    )
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"brightness_pct": 200},
        )
    )
    assert decision.allowed is False
    assert "200" in decision.reason


def test_data_constraint_denies_missing_key() -> None:
    """A rule that pins ``data.brightness_pct`` denies calls without it."""

    policy = AllowlistPolicy(
        _rules(
            AllowedServiceRule(
                service="light.turn_on",
                data={"brightness_pct": [50]},
            )
        )
    )
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"transition": 2},  # different key
        )
    )
    assert decision.allowed is False


def test_data_constraint_multiple_keys_all_required() -> None:
    """When the rule pins multiple ``data`` keys, every one must match."""

    policy = AllowlistPolicy(
        _rules(
            AllowedServiceRule(
                service="light.turn_on",
                data={
                    "brightness_pct": [50, 100],
                    "color_temp": ["warm", "cool"],
                },
            )
        )
    )
    # Both keys match.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            data={"brightness_pct": 50, "color_temp": "warm"},
        )
    )
    assert decision.allowed is True
    # One key matches but the other doesn't.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            data={"brightness_pct": 50, "color_temp": "neon"},
        )
    )
    assert decision.allowed is False


def test_target_and_data_constraints_together() -> None:
    """A rule that pins both target.entity_id and data.brightness_pct."""

    policy = AllowlistPolicy(
        _rules(
            AllowedServiceRule(
                service="light.turn_on",
                target=TargetConstraint(entity_id=["light.kitchen"]),
                data={"brightness_pct": [100]},
            )
        )
    )
    # Matches both.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"brightness_pct": 100},
        )
    )
    assert decision.allowed is True
    # entity matches, brightness wrong.
    decision = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"brightness_pct": 50},
        )
    )
    assert decision.allowed is False


def test_two_rules_with_different_constraints_union() -> None:
    """Multi-constraint rules also union across separate entries."""

    policy = AllowlistPolicy(
        _rules(
            AllowedServiceRule(
                service="light.turn_on",
                target=TargetConstraint(entity_id=["light.kitchen"]),
                data={"brightness_pct": [50]},
            ),
            AllowedServiceRule(
                service="light.turn_on",
                target=TargetConstraint(entity_id=["light.lounge"]),
                data={"brightness_pct": [100]},
            ),
        )
    )
    # First rule fires.
    a = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"brightness_pct": 50},
        )
    )
    # Second rule fires.
    b = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.lounge"},
            data={"brightness_pct": 100},
        )
    )
    # Cross-match: kitchen+100 fails both.
    c = policy.evaluate(
        ServiceCall(
            domain="light",
            service="turn_on",
            target={"entity_id": "light.kitchen"},
            data={"brightness_pct": 100},
        )
    )
    assert a.allowed is True
    assert b.allowed is True
    assert c.allowed is False
