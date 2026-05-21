"""Plugin tool advertisement + policy gating through the brain graph.

ADR-0035 v2.0 PR2 wires plugin-advertised
:class:`caesar.llm.gateway.ToolDefinition`\\s into the LLM-visible
tool list. The brain graph routes the resulting ``tool_use`` for any
plugin tool through the existing
:func:`caesar.praetor.graph._handle_generic_tool` path, so plugin
tools ride the same Policy Engine gate (``allowed_tools``) as the
in-tree calculator / web-search / calendar / notify workers.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.bus.client import Bus
from caesar.db.audit import AuditLogger
from caesar.legion.protocol import TaskResult, WorkerRegistration
from caesar.legion.registry import WorkerRegistry
from caesar.llm.gateway import ChatMessage, ChatResponse, ToolDefinition, ToolUse
from caesar.policy.allowlist import AllowlistPolicy
from caesar.policy.yaml_loader import AllowedToolRule, RulesConfig
from caesar.praetor.graph import build_brain_graph
from tests.conftest import FakeGateway

PLUGIN_TOOL_NAME = "mqtt_publish"


def _plugin_tool() -> ToolDefinition:
    return ToolDefinition(
        name=PLUGIN_TOOL_NAME,
        description="Publish a message to an MQTT topic via the plugin worker.",
        input_schema={
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "payload": {"type": "string"},
            },
            "required": ["topic", "payload"],
        },
    )


def _allow_plugin_policy() -> AllowlistPolicy:
    """Operator opted into the plugin tool via allowed_tools."""

    return AllowlistPolicy(
        RulesConfig(version=1, allowed_tools=[AllowedToolRule(tool=PLUGIN_TOOL_NAME)])
    )


def _deny_plugin_policy() -> AllowlistPolicy:
    """No allowed_tools entry — every plugin tool call falls through to denial."""

    return AllowlistPolicy(RulesConfig(version=1))


class _FakeRegistry(WorkerRegistry):
    """A registry pre-loaded with synthetic workers + a stubbed dispatch.

    Avoids the nats-server dependency for fast unit-level coverage of
    the plugin path. The bus-enabled e2e coverage lives in
    test_plugins_app.py.
    """

    def __init__(self, bus: Bus) -> None:
        super().__init__(bus)
        self._fake_results: dict[str, TaskResult] = {}

    def attach_capability(self, capability: str, worker_id: str = "fake-plugin") -> None:
        """Pretend ``worker_id`` registered with ``capability``."""

        self._workers[worker_id] = WorkerRegistration(
            worker_id=worker_id,
            capabilities=[capability],
            version="0.1.0",
        )
        self._rebuild_rr()

    def queue_result(self, capability: str, result: TaskResult) -> None:
        self._fake_results[capability] = result

    async def dispatch(
        self,
        capability: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        decision_id: str | None = None,
    ) -> TaskResult:
        if capability in self._fake_results:
            return self._fake_results[capability]
        return TaskResult(
            task_id="t-fake",
            worker_id="fake-plugin",
            success=False,
            error=f"no scripted result for {capability!r}",
        )


@pytest.fixture
def fake_bus() -> Bus:
    """An unconnected Bus — the fake registry never dispatches over it."""

    return Bus("nats://127.0.0.1:4222")


@pytest.fixture
def fake_registry(fake_bus: Bus) -> Iterator[_FakeRegistry]:
    yield _FakeRegistry(fake_bus)


async def test_plugin_tool_appears_in_llm_tool_list(
    fake_gateway: FakeGateway,
    engine: AsyncEngine,
    fake_registry: _FakeRegistry,
) -> None:
    """The brain graph advertises plugin tools to the LLM right next
    to in-tree tools — no provenance distinction."""

    audit = AuditLogger(engine)
    plugin_tool = _plugin_tool()

    graph = build_brain_graph(
        gateway=fake_gateway,
        ha=None,
        policy=_allow_plugin_policy(),
        audit=audit,
        registry=fake_registry,
        plugin_tools=[plugin_tool],
    )

    await graph.ainvoke(
        {
            "messages": [ChatMessage(role="user", content="ping")],
            "decision_id": "d-plugin-list",
            "iteration": 0,
        }
    )

    advertised = fake_gateway.calls[0]["tools"]
    assert advertised is not None
    names = [t.name for t in advertised]
    assert PLUGIN_TOOL_NAME in names


async def test_plugin_tool_policy_denial_returns_is_error(
    fake_gateway: FakeGateway,
    engine: AsyncEngine,
    fake_registry: _FakeRegistry,
) -> None:
    """When the policy rejects a plugin tool call, the brain returns an
    error ToolResult and audits ``tool.denied`` (the standard
    GenericToolCall path)."""

    audit = AuditLogger(engine)
    fake_gateway.queue(
        ChatResponse(
            content="",
            model="fake-model",
            input_tokens=1,
            output_tokens=2,
            stop_reason="tool_use",
            tool_uses=[
                ToolUse(
                    id="tu-deny",
                    name=PLUGIN_TOOL_NAME,
                    input={"topic": "home/lights", "payload": "off"},
                )
            ],
        )
    )
    fake_gateway.queue(
        ChatResponse(
            content="Sorry, I can't do that.",
            model="fake-model",
            input_tokens=2,
            output_tokens=3,
        )
    )

    graph = build_brain_graph(
        gateway=fake_gateway,
        ha=None,
        policy=_deny_plugin_policy(),
        audit=audit,
        registry=fake_registry,
        plugin_tools=[_plugin_tool()],
    )

    await graph.ainvoke(
        {
            "messages": [ChatMessage(role="user", content="publish something")],
            "decision_id": "d-plugin-deny",
            "iteration": 0,
        }
    )

    # The second LLM call received the tool_result back, marked as error.
    tool_result = fake_gateway.calls[1]["messages"][-1].tool_results[0]
    assert tool_result.is_error is True
    assert "not on the allow-list" in tool_result.content


async def test_plugin_tool_policy_allow_dispatches_to_registry(
    fake_gateway: FakeGateway,
    engine: AsyncEngine,
    fake_registry: _FakeRegistry,
) -> None:
    """When the policy allows the plugin tool, the brain dispatches
    through the registry and surfaces the worker's result back to
    the LLM."""

    audit = AuditLogger(engine)
    fake_registry.attach_capability(PLUGIN_TOOL_NAME, worker_id="mqtt-plugin")
    fake_registry.queue_result(
        PLUGIN_TOOL_NAME,
        TaskResult(
            task_id="t-ok",
            worker_id="mqtt-plugin",
            success=True,
            result={"published": True, "topic": "home/lights"},
        ),
    )
    fake_gateway.queue(
        ChatResponse(
            content="",
            model="fake-model",
            input_tokens=1,
            output_tokens=2,
            stop_reason="tool_use",
            tool_uses=[
                ToolUse(
                    id="tu-allow",
                    name=PLUGIN_TOOL_NAME,
                    input={"topic": "home/lights", "payload": "on"},
                )
            ],
        )
    )
    fake_gateway.queue(
        ChatResponse(
            content="Done.",
            model="fake-model",
            input_tokens=3,
            output_tokens=4,
        )
    )

    graph = build_brain_graph(
        gateway=fake_gateway,
        ha=None,
        policy=_allow_plugin_policy(),
        audit=audit,
        registry=fake_registry,
        plugin_tools=[_plugin_tool()],
    )

    state = await graph.ainvoke(
        {
            "messages": [ChatMessage(role="user", content="publish something")],
            "decision_id": "d-plugin-allow",
            "iteration": 0,
        }
    )

    assert state["response"].content == "Done."
    tool_result = fake_gateway.calls[1]["messages"][-1].tool_results[0]
    assert tool_result.is_error is False
    assert "published" in tool_result.content


async def test_plugin_tools_not_advertised_when_list_is_empty(
    fake_gateway: FakeGateway,
    engine: AsyncEngine,
) -> None:
    """Default (no plugins installed) behaviour: the LLM tool list is
    unchanged. Operators not running v2.0 plugins see the v1.x shape."""

    audit = AuditLogger(engine)

    graph = build_brain_graph(
        gateway=fake_gateway,
        ha=None,
        policy=_deny_plugin_policy(),
        audit=audit,
    )

    await graph.ainvoke(
        {
            "messages": [ChatMessage(role="user", content="ping")],
            "decision_id": "d-no-plugins",
            "iteration": 0,
        }
    )

    # With no HA + no registry + no plugin tools, the gateway sees no tools.
    assert fake_gateway.calls[0]["tools"] is None
