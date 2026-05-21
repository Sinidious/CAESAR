"""Tests for the ``@plugin`` decorator + manifest accessors."""

from __future__ import annotations

from typing import ClassVar, cast

import pytest
from pydantic import BaseModel

from caesar.legion.protocol import TaskDispatch
from caesar.legion.worker import Worker
from caesar.plugins import (
    PluginContext,
    PluginFactory,
    PluginManifest,
    get_manifest,
    plugin,
)
from caesar.plugins.manifest import MANIFEST_ATTR


class _Settings(BaseModel):
    value: int = 1


class _StubWorker(Worker):
    worker_id: ClassVar[str] = "stub"
    capabilities: ClassVar[list[str]] = ["test.stub"]
    version: ClassVar[str] = "0.1.0"

    async def handle(self, task: TaskDispatch) -> dict[str, object]:  # pragma: no cover
        return {}


def _stub_factory(ctx: PluginContext) -> Worker:  # pragma: no cover - body unused
    return _StubWorker(ctx.bus)


def test_plugin_decorator_attaches_manifest() -> None:
    @plugin(
        worker_id="example",
        capabilities=["test.example"],
        version="1.2.3",
        requires_caesar=">=2.0,<3.0",
        settings_model=_Settings,
    )
    def factory(ctx: PluginContext) -> Worker:  # pragma: no cover - body unused
        return _StubWorker(ctx.bus)

    manifest = get_manifest(factory)
    assert isinstance(manifest, PluginManifest)
    assert manifest.worker_id == "example"
    assert manifest.capabilities == ("test.example",)
    assert manifest.version == "1.2.3"
    assert manifest.requires_caesar == ">=2.0,<3.0"
    assert manifest.settings_model is _Settings


def test_plugin_decorator_returns_callable_unchanged() -> None:
    @plugin(
        worker_id="example",
        capabilities=["test.example"],
        version="1.2.3",
        requires_caesar=">=2.0,<3.0",
    )
    def factory(ctx: PluginContext) -> Worker:  # pragma: no cover - body unused
        return _StubWorker(ctx.bus)

    # Decorator returns the same callable, just with an attached manifest.
    assert hasattr(factory, MANIFEST_ATTR)
    assert factory.__name__ == "factory"


def test_get_manifest_returns_none_for_undecorated() -> None:
    assert get_manifest(_stub_factory) is None


def test_get_manifest_returns_none_when_attribute_is_wrong_type() -> None:
    # Use a fresh callable so the assignment doesn't leak across tests.
    fn = cast(PluginFactory, lambda ctx: _StubWorker(ctx.bus))  # pragma: no cover
    setattr(fn, MANIFEST_ATTR, "not a manifest")
    assert get_manifest(fn) is None


def test_plugin_decorator_validates_worker_id() -> None:
    with pytest.raises(ValueError, match="worker_id"):
        plugin(
            worker_id="",
            capabilities=["x"],
            version="0.1.0",
            requires_caesar=">=2,<3",
        )


def test_plugin_decorator_validates_capabilities() -> None:
    with pytest.raises(ValueError, match="capabilities"):
        plugin(
            worker_id="x",
            capabilities=[],
            version="0.1.0",
            requires_caesar=">=2,<3",
        )


def test_plugin_decorator_validates_version() -> None:
    with pytest.raises(ValueError, match="version"):
        plugin(
            worker_id="x",
            capabilities=["test.x"],
            version="",
            requires_caesar=">=2,<3",
        )


def test_plugin_decorator_validates_requires_caesar() -> None:
    with pytest.raises(ValueError, match="requires_caesar"):
        plugin(
            worker_id="x",
            capabilities=["test.x"],
            version="0.1.0",
            requires_caesar="",
        )


def test_plugin_decorator_attaches_tool_definitions() -> None:
    from caesar.llm.gateway import ToolDefinition

    tool = ToolDefinition(name="test.example", description="t", input_schema={"type": "object"})

    @plugin(
        worker_id="example",
        capabilities=["test.example"],
        version="0.1.0",
        requires_caesar=">=2,<3",
        tool_definitions=[tool],
    )
    def factory(ctx: PluginContext) -> Worker:  # pragma: no cover
        return _StubWorker(ctx.bus)

    manifest = get_manifest(factory)
    assert manifest is not None
    assert manifest.tool_definitions == (tool,)


def test_plugin_decorator_defaults_tool_definitions_to_empty() -> None:
    @plugin(
        worker_id="example",
        capabilities=["test.example"],
        version="0.1.0",
        requires_caesar=">=2,<3",
    )
    def factory(ctx: PluginContext) -> Worker:  # pragma: no cover
        return _StubWorker(ctx.bus)

    manifest = get_manifest(factory)
    assert manifest is not None
    assert manifest.tool_definitions == ()


def test_plugin_decorator_rejects_tool_not_in_capabilities() -> None:
    from caesar.llm.gateway import ToolDefinition

    rogue = ToolDefinition(
        name="not.declared",
        description="t",
        input_schema={"type": "object"},
    )
    with pytest.raises(ValueError, match=r"tool_definition 'not\.declared'"):
        plugin(
            worker_id="example",
            capabilities=["test.example"],
            version="0.1.0",
            requires_caesar=">=2,<3",
            tool_definitions=[rogue],
        )


def test_plugin_manifest_is_frozen() -> None:
    from dataclasses import FrozenInstanceError

    @plugin(
        worker_id="x",
        capabilities=["test.x"],
        version="0.1.0",
        requires_caesar=">=2,<3",
    )
    def factory(ctx: PluginContext) -> Worker:  # pragma: no cover
        return _StubWorker(ctx.bus)

    manifest = get_manifest(factory)
    assert manifest is not None
    with pytest.raises(FrozenInstanceError):
        manifest.worker_id = "mutated"  # type: ignore[misc]


def test_plugin_manifest_capabilities_tuple_preserves_order() -> None:
    @plugin(
        worker_id="x",
        capabilities=["b.cap", "a.cap"],
        version="0.1.0",
        requires_caesar=">=2,<3",
    )
    def factory(ctx: PluginContext) -> Worker:  # pragma: no cover
        return _StubWorker(ctx.bus)

    manifest = get_manifest(factory)
    assert manifest is not None
    assert manifest.capabilities == ("b.cap", "a.cap")
