"""Plugin factories used by the loader test suite.

Imported via synthetic :class:`importlib.metadata.EntryPoint` objects
so the loader exercises the real ``entry.load()`` path. The factories
here are *not* registered as entry points in CAESAR's own
``pyproject.toml`` — they exist only to back the synthetic EntryPoints
the tests construct.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel

from caesar.bus.client import Bus
from caesar.legion.protocol import TaskDispatch
from caesar.legion.worker import Worker
from caesar.plugins import PluginContext, plugin


class EchoSettings(BaseModel):
    """Settings model for the echo plugin fixture."""

    suffix: str = "!"
    repeat: int = 1


class _EchoPluginWorker(Worker):
    worker_id: ClassVar[str] = "echo_plugin"
    capabilities: ClassVar[list[str]] = ["test.echo_plugin"]
    version: ClassVar[str] = "0.1.0"

    def __init__(self, bus: Bus, *, settings: EchoSettings) -> None:
        super().__init__(bus)
        self._settings = settings

    async def handle(self, task: TaskDispatch) -> dict[str, object]:
        message = str(task.payload.get("message", ""))
        return {
            "echoed": (message + self._settings.suffix) * self._settings.repeat,
        }


@plugin(
    worker_id="echo_plugin",
    capabilities=["test.echo_plugin"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
    settings_model=EchoSettings,
)
def build_echo_plugin(ctx: PluginContext) -> Worker:
    assert isinstance(ctx.plugin_settings, EchoSettings)
    return _EchoPluginWorker(ctx.bus, settings=ctx.plugin_settings)


class _NoSettingsWorker(Worker):
    worker_id: ClassVar[str] = "no_settings_plugin"
    capabilities: ClassVar[list[str]] = ["test.no_settings"]
    version: ClassVar[str] = "0.1.0"

    async def handle(self, task: TaskDispatch) -> dict[str, object]:
        return {"ok": True}


@plugin(
    worker_id="no_settings_plugin",
    capabilities=["test.no_settings"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
)
def build_no_settings_plugin(ctx: PluginContext) -> Worker:
    assert ctx.plugin_settings is None
    return _NoSettingsWorker(ctx.bus)


@plugin(
    worker_id="wrong_name_plugin",
    capabilities=["test.wrong_name"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
)
def build_wrong_name(ctx: PluginContext) -> Worker:  # pragma: no cover - never invoked
    raise AssertionError("entry point name mismatch should be caught before factory runs")


@plugin(
    worker_id="version_mismatch_plugin",
    capabilities=["test.version_mismatch"],
    version="0.1.0",
    requires_caesar=">=99,<100",
)
def build_version_mismatch(ctx: PluginContext) -> Worker:  # pragma: no cover - never invoked
    raise AssertionError("version-mismatched factories should not be invoked")


@plugin(
    worker_id="bad_specifier_plugin",
    capabilities=["test.bad_specifier"],
    version="0.1.0",
    requires_caesar="not a real specifier",
)
def build_bad_specifier(ctx: PluginContext) -> Worker:  # pragma: no cover
    raise AssertionError("invalid-specifier factories should not be invoked")


class _RequiredSettings(BaseModel):
    api_key: str  # no default — env var must be set


@plugin(
    worker_id="settings_required_plugin",
    capabilities=["test.settings_required"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
    settings_model=_RequiredSettings,
)
def build_settings_required(ctx: PluginContext) -> Worker:  # pragma: no cover
    raise AssertionError("invoked only when settings validation passes")


@plugin(
    worker_id="factory_raises_plugin",
    capabilities=["test.factory_raises"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
)
def build_factory_raises(ctx: PluginContext) -> Worker:
    raise RuntimeError("plugin factory blew up")


class _IdentityLiarWorker(Worker):
    worker_id: ClassVar[str] = "different_id"
    capabilities: ClassVar[list[str]] = ["test.identity_liar"]
    version: ClassVar[str] = "0.1.0"

    async def handle(self, task: TaskDispatch) -> dict[str, object]:  # pragma: no cover
        return {}


@plugin(
    worker_id="identity_liar_plugin",
    capabilities=["test.identity_liar"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
)
def build_identity_liar(ctx: PluginContext) -> Worker:
    return _IdentityLiarWorker(ctx.bus)


def build_undecorated(ctx: PluginContext) -> Worker:  # pragma: no cover
    raise AssertionError("the loader should reject this before invoking it")
