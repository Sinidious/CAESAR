"""Proactive brain entry (ADR-0030).

Glue between the :class:`Scheduler` and the existing brain graph. The
scheduler fires :class:`Trigger`\\s; :class:`ProactiveRunner.fire`
turns each one into a brain invocation with:

- A ``decision_id`` prefixed ``proactive-<trigger_id>-<rand>`` so audit
  rows from this run are trivially greppable in the dashboard.
- A system prompt composed with ``proactive=True`` so the safety
  preamble biases the LLM toward *summarise + notify* over
  *act on the house* — operators who explicitly want a scheduled run
  to flip switches must still allow those services in ``policy.yaml``.
- The operator's current system-prompt override (same hot-swap path as
  ``/v1/chat`` reads).

The runner intentionally builds a fresh graph per fire. Graphs are
cheap (a LangGraph compile over our 2-node state machine) and this
keeps the runner stateless — useful if v1.6 ever wants to dispatch
proactive fires across multiple Praetor instances.
"""

from __future__ import annotations

import uuid

from caesar.db.audit import AuditLogger
from caesar.db.settings_store import SettingsStore
from caesar.ha.client import HAClient
from caesar.legion.registry import WorkerRegistry
from caesar.llm.gateway import ChatMessage, LLMGateway, ToolDefinition
from caesar.log import get_logger
from caesar.memory.facts import FactsStore
from caesar.memory.recall import EpisodeRecaller
from caesar.memory.templates import render_episodes_block, render_facts_block
from caesar.policy.engine import Policy
from caesar.proactive.triggers import Trigger

logger = get_logger("caesar.proactive.runner")


class ProactiveRunner:
    """Runs proactive triggers through the brain graph."""

    def __init__(
        self,
        *,
        gateway: LLMGateway,
        ha: HAClient | None,
        policy: Policy,
        audit: AuditLogger,
        registry: WorkerRegistry | None,
        settings_store: SettingsStore,
        default_model: str,
        default_prompt: str,
        facts_store: FactsStore | None = None,
        facts_inject_enabled: bool = True,
        facts_max: int = 30,
        facts_max_chars: int = 2048,
        episode_recaller: EpisodeRecaller | None = None,
        episode_recall_enabled: bool = True,
        episode_recall_max_chars: int = 2048,
        plugin_tools: list[ToolDefinition] | None = None,
    ) -> None:
        self._gateway = gateway
        self._ha = ha
        self._policy = policy
        self._audit = audit
        self._registry = registry
        self._settings_store = settings_store
        self._default_model = default_model
        self._default_prompt = default_prompt
        self._facts_store = facts_store
        self._facts_inject_enabled = facts_inject_enabled
        self._facts_max = facts_max
        self._facts_max_chars = facts_max_chars
        self._episode_recaller = episode_recaller
        self._episode_recall_enabled = episode_recall_enabled
        self._episode_recall_max_chars = episode_recall_max_chars
        # ADR-0035 v2.0 PR2: plugin-advertised LLM tools threaded into
        # every proactive brain invocation so a scheduled / event-driven
        # run can call plugin tools just like /v1/chat can.
        self._plugin_tools = plugin_tools or []

    async def fire(self, trigger: Trigger) -> None:
        """Run ``trigger.prompt`` through the brain graph.

        The Scheduler is responsible for ``trigger.fired`` /
        ``trigger.completed`` / ``trigger.error`` audit rows; this
        method only invokes the graph and lets tool-level audit rows
        (``tool.called`` etc.) propagate from there.
        """

        # Local imports break a module-load cycle: caesar.praetor.app
        # imports this module at top-level, and caesar.praetor.graph
        # transitively imports caesar.praetor.app via the package
        # __init__. Deferring the import to call time avoids it.
        from caesar.praetor.graph import build_brain_graph
        from caesar.praetor.safety import compose_system_prompt

        decision_id = f"proactive-{trigger.id}-{uuid.uuid4().hex[:12]}"
        overridden = await self._settings_store.get_system_prompt()
        effective_prompt = overridden or self._default_prompt
        # v1.8 (ADR-0033): inject personal facts into the proactive run
        # too. The fact extractor's signal that "the operator told me X"
        # matters at least as much in proactive prompts as reactive ones.
        facts_block: str | None = None
        if self._facts_store is not None and self._facts_inject_enabled:
            facts_block = render_facts_block(
                await self._facts_store.list_all(),
                max_facts=self._facts_max,
                max_chars=self._facts_max_chars,
            )
        # v1.9 (ADR-0034 §3): the trigger prompt is what the scheduler
        # is asking CAESAR about, so it's the natural recall query.
        # Same recall + audit path as /v1/chat — surfaced episodes get
        # a memory.episode.recalled row each.
        episodes_block: str | None = None
        if self._episode_recaller is not None and self._episode_recall_enabled:
            recalled = await self._episode_recaller.recall(trigger.prompt, decision_id=decision_id)
            if recalled:
                episodes_block = render_episodes_block(
                    [r.episode for r in recalled],
                    max_chars=self._episode_recall_max_chars,
                )
        system = compose_system_prompt(
            effective_prompt,
            proactive=True,
            facts_block=facts_block,
            episodes_block=episodes_block,
        )
        graph = build_brain_graph(
            gateway=self._gateway,
            ha=self._ha,
            policy=self._policy,
            audit=self._audit,
            registry=self._registry,
            plugin_tools=self._plugin_tools,
        )
        logger.info(
            "proactive.fire",
            trigger_id=trigger.id,
            decision_id=decision_id,
            model=self._default_model,
        )
        await graph.ainvoke(
            {
                "messages": [ChatMessage(role="user", content=trigger.prompt)],
                "system": system,
                "model": self._default_model,
                "decision_id": decision_id,
                "iteration": 0,
            }
        )
