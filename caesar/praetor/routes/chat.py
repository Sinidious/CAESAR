"""``/v1/chat`` — the v0.2 gate endpoint.

Accepts a list of messages, runs them through the brain graph
(:func:`caesar.praetor.graph.build_brain_graph`), and returns the
final assistant reply plus the decision and audit ids. If the model
emits ``call_service`` tool calls, the graph dispatches them through
the Policy Engine + HA Bridge before continuing — that's how
"turn on the kitchen light" lands as an actual HA service call.
"""

from __future__ import annotations

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from caesar.config import CaesarSettings
from caesar.db.audit import AuditLogger
from caesar.db.settings_store import SettingsStore
from caesar.ha.client import HAClient
from caesar.legion.registry import WorkerRegistry
from caesar.llm.gateway import ChatMessage, ChatResponse, LLMGateway, ToolDefinition
from caesar.memory.facts import FactsStore
from caesar.memory.recall import EpisodeRecaller
from caesar.memory.templates import render_episodes_block, render_facts_block
from caesar.metrics import CHAT_DURATION
from caesar.policy.engine import Policy
from caesar.praetor.graph import build_brain_graph

router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)
    model: str | None = None


class ChatResponseBody(BaseModel):
    message: ChatMessage
    model: str
    decision_id: str
    audit_log_id: int
    usage: dict[str, int]


def _get_settings(request: Request) -> CaesarSettings:
    return cast(CaesarSettings, request.app.state.settings)


def _get_gateway(request: Request) -> LLMGateway:
    return cast(LLMGateway, request.app.state.gateway)


def _get_audit(request: Request) -> AuditLogger:
    return cast(AuditLogger, request.app.state.audit)


def _get_ha(request: Request) -> HAClient | None:
    return cast(HAClient | None, request.app.state.ha)


def _get_policy(request: Request) -> Policy:
    return cast(Policy, request.app.state.policy)


def _get_registry(request: Request) -> WorkerRegistry | None:
    return cast(WorkerRegistry | None, request.app.state.registry)


def _get_settings_store(request: Request) -> SettingsStore:
    return cast(SettingsStore, request.app.state.settings_store)


def _get_facts_store(request: Request) -> FactsStore | None:
    """v1.8: facts store is wired in the lifespan when configured."""

    return cast("FactsStore | None", getattr(request.app.state, "facts_store", None))


def _get_episode_recaller(request: Request) -> EpisodeRecaller | None:
    """v1.9: present when an embedder is configured. ``None`` skips recall."""

    return cast("EpisodeRecaller | None", getattr(request.app.state, "episode_recaller", None))


def _get_plugin_tools(request: Request) -> list[ToolDefinition]:
    """ADR-0035 v2.0 PR2: plugin-advertised LLM tools.

    Populated at lifespan start from each loaded plugin's manifest.
    Default empty list when no plugins are installed (or when bus is
    disabled and the loader was skipped).
    """

    return cast(
        list[ToolDefinition],
        getattr(request.app.state, "plugin_tool_definitions", []),
    )


@router.post("/v1/chat", response_model=ChatResponseBody)
async def chat(
    body: ChatRequest,
    settings: Annotated[CaesarSettings, Depends(_get_settings)],
    gateway: Annotated[LLMGateway, Depends(_get_gateway)],
    audit: Annotated[AuditLogger, Depends(_get_audit)],
    ha: Annotated[HAClient | None, Depends(_get_ha)],
    policy: Annotated[Policy, Depends(_get_policy)],
    registry: Annotated[WorkerRegistry | None, Depends(_get_registry)],
    settings_store: Annotated[SettingsStore, Depends(_get_settings_store)],
    facts_store: Annotated[FactsStore | None, Depends(_get_facts_store)],
    episode_recaller: Annotated[EpisodeRecaller | None, Depends(_get_episode_recaller)],
    plugin_tools: Annotated[list[ToolDefinition], Depends(_get_plugin_tools)],
) -> ChatResponseBody:
    decision_id = uuid.uuid4().hex
    overridden_prompt = await settings_store.get_system_prompt()
    effective_prompt = overridden_prompt or settings.llm.system_prompt

    # v1.8 (ADR-0033): inject personal facts into the system prompt.
    # Computed once here so every iteration of the brain's tool-use
    # loop sees the same block.
    facts_block: str | None = None
    inject_cfg = settings.memory.facts_inject
    if facts_store is not None and inject_cfg.enabled:
        facts_block = render_facts_block(
            await facts_store.list_all(),
            max_facts=inject_cfg.max_facts,
            max_chars=inject_cfg.max_chars,
        )

    # v1.9 (ADR-0034 §3): auto-recall against the latest user message.
    # Computed once per turn — the recaller bumps recall_count and
    # emits memory.episode.recalled rows on every surfaced episode,
    # so the audit timeline shows what got pulled in and why.
    episodes_block: str | None = None
    recall_cfg = settings.memory.episodes_recall
    if episode_recaller is not None and recall_cfg.enabled:
        latest_user_query: str | None = next(
            (m.content for m in reversed(body.messages) if m.role == "user" and m.content),
            None,
        )
        if latest_user_query is not None:
            recalled = await episode_recaller.recall(latest_user_query, decision_id=decision_id)
            if recalled:
                episodes_block = render_episodes_block(
                    [r.episode for r in recalled],
                    max_chars=recall_cfg.max_chars,
                )

    graph = build_brain_graph(
        gateway=gateway,
        ha=ha,
        policy=policy,
        audit=audit,
        registry=registry,
        plugin_tools=plugin_tools,
    )
    with CHAT_DURATION.time():
        state = await graph.ainvoke(
            {
                "messages": body.messages,
                "system": effective_prompt,
                "model": body.model or settings.llm.model,
                "decision_id": decision_id,
                "iteration": 0,
                "facts_block": facts_block,
                "episodes_block": episodes_block,
            }
        )
    response: ChatResponse = state["response"]

    audit_id = await audit.record(
        "chat.completed",
        {
            "decision_id": decision_id,
            "model": response.model,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "messages": [m.model_dump() for m in body.messages],
            "reply": response.content,
            "iterations": state.get("iteration", 1),
        },
    )

    return ChatResponseBody(
        message=ChatMessage(role="assistant", content=response.content),
        model=response.model,
        decision_id=decision_id,
        audit_log_id=audit_id,
        usage={
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
        },
    )
