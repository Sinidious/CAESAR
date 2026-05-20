"""Tests for the plugin loader (ADR-0035).

The loader is exercised end-to-end against synthetic
:class:`importlib.metadata.EntryPoint` objects that point at real
fixture factories in ``tests._plugin_fixtures``. Every test goes
through the actual ``entry.load()`` import path so the resolution
machinery is covered too.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from importlib.metadata import EntryPoint
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.bus.client import Bus
from caesar.config import CaesarSettings, PluginsSettings
from caesar.db.audit import AuditLogger
from caesar.plugins import PluginContext, get_manifest, plugin
from caesar.plugins.loader import (
    ENTRY_POINT_GROUP,
    REJECT_CAPABILITY_COLLISION,
    REJECT_FACTORY_ERROR,
    REJECT_IDENTITY_MISMATCH,
    REJECT_IMPORT_ERROR,
    REJECT_INVALID_REQUIRES,
    REJECT_MISSING_MANIFEST,
    REJECT_NAME_MISMATCH,
    REJECT_NOT_IN_ALLOWLIST,
    REJECT_SETTINGS_ERROR,
    REJECT_VERSION_MISMATCH,
    REJECT_WORKER_ID_COLLISION,
    build_plugin_settings,
    load_plugins,
    load_plugins_with_outcomes,
)

# --- Helpers -----------------------------------------------------------------


@dataclass
class _FakeDistMetadata:
    name: str

    def __getitem__(self, key: str) -> str:
        if key == "Name":
            return self.name
        raise KeyError(key)

    def __contains__(self, key: str) -> bool:
        return key == "Name"

    def get(self, key: str, default: object = None) -> object:
        return self.name if key == "Name" else default


@dataclass
class _FakeDist:
    name: str

    @property
    def metadata(self) -> _FakeDistMetadata:
        return _FakeDistMetadata(self.name)


def _ep(
    name: str,
    value: str,
    *,
    distribution: str | None = None,
) -> EntryPoint:
    """Build an EntryPoint synthetically and optionally fake its distribution.

    The stdlib EntryPoint dataclass exposes ``dist`` as a settable
    attribute when constructed directly, so test allowlist coverage
    doesn't require installing a real distribution.
    """

    ep = EntryPoint(name=name, value=value, group=ENTRY_POINT_GROUP)
    if distribution is not None:
        # ``EntryPoint.dist`` is normally a property populated by the
        # metadata machinery; injecting into ``__dict__`` lets a synthetic
        # EntryPoint expose a fake distribution without monkeypatching.
        ep.__dict__["dist"] = _FakeDist(distribution)
    return ep


def _settings(
    *,
    enabled: bool = True,
    allowlist: list[str] | None = None,
) -> CaesarSettings:
    return CaesarSettings(plugins=PluginsSettings(enabled=enabled, allowlist=allowlist))


# --- Fixtures ----------------------------------------------------------------


@pytest.fixture
async def audit(engine: AsyncEngine) -> AsyncIterator[AuditLogger]:
    yield AuditLogger(engine)


@pytest.fixture
def gateway(fake_gateway: Any) -> Any:
    return fake_gateway


@pytest.fixture
def bus() -> Bus:
    """An unconnected Bus.

    The loader never touches the bus itself — it threads it into
    :class:`PluginContext`. Plugin workers do not subscribe until
    ``worker.start()`` is called, which we deliberately skip in
    loader-only tests. This local fixture overrides the global
    ``bus`` fixture, which would otherwise pull in nats-server.
    """

    return Bus("nats://127.0.0.1:4222")


@pytest.fixture(autouse=True)
def _clear_plugin_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Strip any inherited CAESAR_PLUGINS__ env vars so tests are isolated."""

    import os

    for key in list(os.environ):
        if key.startswith("CAESAR_PLUGINS__"):
            monkeypatch.delenv(key, raising=False)
    yield


async def _collect_audit_events(engine: AsyncEngine) -> list[dict[str, Any]]:
    """Return every row from the audit_log table, oldest first."""

    from sqlalchemy import select

    from caesar.db.schema import audit_log

    async with engine.begin() as conn:
        result = await conn.execute(
            select(audit_log.c.event_type, audit_log.c.payload).order_by(audit_log.c.id)
        )
        return [{"event_type": row.event_type, "payload": dict(row.payload)} for row in result]


# --- Happy path --------------------------------------------------------------


async def test_load_plugins_constructs_decorated_workers(
    bus: Bus, audit: AuditLogger, gateway: Any, engine: AsyncEngine
) -> None:
    settings = _settings()
    entries = [_ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin")]

    workers = await load_plugins(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert len(workers) == 1
    worker = workers[0]
    assert worker.worker_id == "echo_plugin"
    assert worker.capabilities == ["test.echo_plugin"]

    events = await _collect_audit_events(engine)
    assert [e["event_type"] for e in events] == ["plugin.load.succeeded"]
    payload = events[0]["payload"]
    assert payload["worker_id"] == "echo_plugin"
    assert payload["entry_point"] == "echo_plugin"
    assert payload["capabilities"] == ["test.echo_plugin"]


async def test_load_plugins_skips_when_disabled(
    bus: Bus, audit: AuditLogger, gateway: Any, engine: AsyncEngine
) -> None:
    settings = _settings(enabled=False)
    entries = [_ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin")]

    workers = await load_plugins(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert workers == []
    # Disabled means no entry-point processing, so nothing audits.
    assert await _collect_audit_events(engine) == []


async def test_load_plugins_no_settings_model_passes_none(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("no_settings_plugin", "tests._plugin_fixtures:build_no_settings_plugin")]

    workers = await load_plugins(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert len(workers) == 1
    assert workers[0].worker_id == "no_settings_plugin"


# --- Rejection paths ---------------------------------------------------------


async def test_load_plugins_rejects_import_error(
    bus: Bus, audit: AuditLogger, gateway: Any, engine: AsyncEngine
) -> None:
    settings = _settings()
    entries = [_ep("ghost", "tests._does_not_exist:fn")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_IMPORT_ERROR
    assert outcomes[0].worker is None
    events = await _collect_audit_events(engine)
    assert events[0]["event_type"] == "plugin.load.rejected"
    assert events[0]["payload"]["reason"] == REJECT_IMPORT_ERROR


async def test_load_plugins_rejects_missing_manifest(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("undecorated", "tests._plugin_fixtures:build_undecorated")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_MISSING_MANIFEST


async def test_load_plugins_rejects_entry_point_name_mismatch(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    # Entry point name is "echo_plugin" but the factory's manifest
    # declares worker_id="wrong_name_plugin".
    entries = [_ep("echo_plugin", "tests._plugin_fixtures:build_wrong_name")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_NAME_MISMATCH


async def test_load_plugins_rejects_invalid_requires_caesar(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("bad_specifier_plugin", "tests._plugin_fixtures:build_bad_specifier")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_INVALID_REQUIRES


async def test_load_plugins_rejects_version_mismatch(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [
        _ep("version_mismatch_plugin", "tests._plugin_fixtures:build_version_mismatch"),
    ]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_VERSION_MISMATCH


async def test_load_plugins_rejects_worker_id_collision_with_existing(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
        existing_worker_ids=["echo_plugin"],
    )

    assert outcomes[0].reason == REJECT_WORKER_ID_COLLISION


async def test_load_plugins_rejects_capability_collision_with_existing(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
        existing_capabilities=["test.echo_plugin"],
    )

    assert outcomes[0].reason == REJECT_CAPABILITY_COLLISION


async def test_load_plugins_rejects_collision_between_two_plugins(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    """Second discovery of the same worker_id is rejected by the loader's
    in-loop collision tracking, not the existing-worker set."""

    settings = _settings()
    entries = [
        _ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin"),
        _ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin"),
    ]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason is None
    assert outcomes[1].reason == REJECT_WORKER_ID_COLLISION


async def test_load_plugins_rejects_settings_validation_failure(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    """When the env vars don't satisfy the plugin's settings model the
    loader rejects cleanly rather than crashing the lifespan."""

    settings = _settings()
    entries = [
        _ep("settings_required_plugin", "tests._plugin_fixtures:build_settings_required"),
    ]

    # Don't set CAESAR_PLUGINS__SETTINGS_REQUIRED_PLUGIN__API_KEY — the
    # field has no default, so Pydantic raises ValidationError.
    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_SETTINGS_ERROR


async def test_load_plugins_accepts_settings_supplied_via_env(
    bus: Bus,
    audit: AuditLogger,
    gateway: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAESAR_PLUGINS__SETTINGS_REQUIRED_PLUGIN__API_KEY", "sk-test")

    settings = _settings()
    entries = [
        _ep("settings_required_plugin", "tests._plugin_fixtures:build_settings_required"),
    ]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    # build_settings_required raises by design — but settings load succeeds
    # first, so the rejection reason switches to FACTORY_ERROR (not SETTINGS).
    assert outcomes[0].reason == REJECT_FACTORY_ERROR


async def test_load_plugins_rejects_factory_error(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("factory_raises_plugin", "tests._plugin_fixtures:build_factory_raises")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_FACTORY_ERROR
    assert outcomes[0].detail is not None
    assert "RuntimeError" in outcomes[0].detail


async def test_load_plugins_rejects_identity_mismatch(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings()
    entries = [_ep("identity_liar_plugin", "tests._plugin_fixtures:build_identity_liar")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_IDENTITY_MISMATCH


# --- Allowlist --------------------------------------------------------------


async def test_load_plugins_allowlist_excludes_unlisted(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings(allowlist=["caesar-plugin-other"])
    entries = [
        _ep(
            "echo_plugin",
            "tests._plugin_fixtures:build_echo_plugin",
            distribution="caesar-plugin-echo",
        ),
    ]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_NOT_IN_ALLOWLIST
    assert outcomes[0].worker is None


async def test_load_plugins_allowlist_admits_listed(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    settings = _settings(allowlist=["caesar-plugin-echo"])
    entries = [
        _ep(
            "echo_plugin",
            "tests._plugin_fixtures:build_echo_plugin",
            distribution="caesar-plugin-echo",
        ),
    ]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason is None
    assert outcomes[0].worker is not None


async def test_load_plugins_allowlist_with_unknown_distribution_excludes(
    bus: Bus, audit: AuditLogger, gateway: Any
) -> None:
    """When the entry-point's distribution is unknown (None) and an
    allowlist is set, the plugin is excluded — operator opted in to
    a strict surface."""

    settings = _settings(allowlist=["caesar-plugin-echo"])
    entries = [_ep("echo_plugin", "tests._plugin_fixtures:build_echo_plugin")]

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert outcomes[0].reason == REJECT_NOT_IN_ALLOWLIST


# --- Settings-injection helper ----------------------------------------------


class _SampleSettings(BaseModel):
    broker_url: str = "mqtt://default"
    timeout: int = 30


def test_build_plugin_settings_reads_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAESAR_PLUGINS__SAMPLE__BROKER_URL", "mqtt://override:1883")
    monkeypatch.setenv("CAESAR_PLUGINS__SAMPLE__TIMEOUT", "60")

    instance = build_plugin_settings(_SampleSettings, worker_id="sample")

    assert isinstance(instance, _SampleSettings)
    assert instance.broker_url == "mqtt://override:1883"
    assert instance.timeout == 60


def test_build_plugin_settings_uses_model_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No CAESAR_PLUGINS__SAMPLE__* env vars — defaults must win.
    instance = build_plugin_settings(_SampleSettings, worker_id="sample")

    assert instance.broker_url == "mqtt://default"
    assert instance.timeout == 30


# --- PluginContext shape ----------------------------------------------------


async def test_plugin_factory_sees_populated_context(
    bus: Bus,
    audit: AuditLogger,
    gateway: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Smoke test that PluginContext arrives with every collaborator set."""

    captured: list[PluginContext] = []

    @plugin(
        worker_id="capture_ctx",
        capabilities=["test.capture_ctx"],
        version="0.1.0",
        requires_caesar=">=0.1,<2",
        settings_model=_SampleSettings,
    )
    def factory(ctx: PluginContext) -> Any:
        captured.append(ctx)
        # Return a minimal Worker so the loader's identity check passes.
        from typing import ClassVar

        from caesar.legion.protocol import TaskDispatch
        from caesar.legion.worker import Worker

        class _W(Worker):
            worker_id: ClassVar[str] = "capture_ctx"
            capabilities: ClassVar[list[str]] = ["test.capture_ctx"]
            version: ClassVar[str] = "0.1.0"

            async def handle(self, task: TaskDispatch) -> dict[str, object]:
                return {}

        return _W(ctx.bus)

    # Register the just-defined factory under a stable module path so
    # the entry-point can resolve it through importlib.
    import sys
    import types

    mod = types.ModuleType("tests._plugins_dynamic_capture")
    mod.factory = factory  # type: ignore[attr-defined]
    sys.modules["tests._plugins_dynamic_capture"] = mod

    monkeypatch.setenv("CAESAR_PLUGINS__CAPTURE_CTX__BROKER_URL", "mqtt://xyz")

    settings = _settings()
    entries = [_ep("capture_ctx", "tests._plugins_dynamic_capture:factory")]

    workers = await load_plugins(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        entry_points_iter=entries,
    )

    assert len(workers) == 1
    assert len(captured) == 1
    ctx = captured[0]
    assert ctx.bus is bus
    assert ctx.audit is audit
    assert ctx.gateway is gateway
    assert ctx.settings is settings
    assert isinstance(ctx.plugin_settings, _SampleSettings)
    assert ctx.plugin_settings.broker_url == "mqtt://xyz"
    assert ctx.worker_id == "capture_ctx"

    # Manifest is still introspectable after registration.
    assert get_manifest(factory) is not None
