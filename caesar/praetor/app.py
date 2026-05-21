"""FastAPI app factory (ADR-0006).

The factory takes optional overrides so tests can inject a fake
gateway / engine / settings without monkeypatching globals.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar import __version__
from caesar.bus.client import Bus, BusAuth
from caesar.config import CaesarSettings, LLMProvider, get_settings
from caesar.db.audit import AuditLogger
from caesar.db.engine import create_engine
from caesar.db.settings_store import SettingsStore
from caesar.ha.client import HAClient
from caesar.legion.calculator import CalculatorWorker
from caesar.legion.calendar_read import CalDAVClient, CalendarReadWorker
from caesar.legion.memory_recall import MemoryRecallWorker
from caesar.legion.notify import NotifyClient, NotifyWorker
from caesar.legion.registry import WorkerRegistry
from caesar.legion.semantic_recall import SemanticRecallWorker
from caesar.legion.web_search import WebSearchClient, WebSearchWorker
from caesar.legion.worker import Worker
from caesar.llm.anthropic import AnthropicProvider
from caesar.llm.embeddings import Embedder, StubEmbedder, VoyageEmbedder
from caesar.llm.gateway import LLMGateway, ToolDefinition
from caesar.llm.ollama import OllamaProvider
from caesar.llm.openai import OpenAIProvider
from caesar.llm.router import TaskRouter
from caesar.log import configure_logging, get_logger
from caesar.memory.episodes import EpisodesStore
from caesar.memory.extract import MemoryExtractor
from caesar.memory.facts import FactsStore
from caesar.memory.recall import EpisodeRecaller
from caesar.memory.retention import RetentionSweeper
from caesar.memory.semantic import SemanticIndexer
from caesar.memory.summarise import MemorySummariser
from caesar.metrics import register_app_collector, unregister_collector
from caesar.plugins.loader import load_plugins_with_outcomes
from caesar.policy.allowlist import AllowlistPolicy
from caesar.policy.engine import DenyAllPolicy, Policy
from caesar.policy.yaml_loader import load_rules
from caesar.praetor.api_auth import api_token_middleware, warn_if_lan_bind_without_token
from caesar.praetor.audit_bus import AuditEventBus
from caesar.praetor.dashboard import build_router as build_dashboard_router
from caesar.praetor.dashboard.rate_limit import LoginRateLimiter
from caesar.praetor.dashboard.routes import STATIC_DIR as DASHBOARD_STATIC_DIR
from caesar.praetor.dashboard.security_headers import dashboard_security_headers_middleware
from caesar.praetor.middleware import request_id_middleware
from caesar.praetor.routes import chat, devices, health, webhook
from caesar.praetor.routes import metrics as metrics_route
from caesar.proactive import (
    HAEventDriver,
    Scheduler,
    WebhookDispatcher,
    load_triggers,
)
from caesar.proactive.runner import ProactiveRunner
from caesar.tracing import setup_tracing, shutdown_tracing


def _build_provider(
    provider: LLMProvider,
    *,
    model: str,
    settings: CaesarSettings,
) -> LLMGateway:
    """Construct one provider gateway from its sub-settings."""

    if provider == "anthropic":
        api_key = settings.llm.anthropic.api_key or settings.llm.api_key
        if api_key is None:
            raise RuntimeError(
                "CAESAR_LLM__ANTHROPIC__API_KEY (or legacy CAESAR_LLM__API_KEY) "
                "is required when provider=anthropic and no gateway is injected.",
            )
        return AnthropicProvider(
            api_key=api_key.get_secret_value(),
            default_model=model,
            default_max_tokens=settings.llm.max_tokens,
        )
    if provider == "openai":
        if settings.llm.openai.api_key is None:
            raise RuntimeError(
                "CAESAR_LLM__OPENAI__API_KEY is required when provider=openai.",
            )
        return OpenAIProvider(
            api_key=settings.llm.openai.api_key.get_secret_value(),
            default_model=model,
            default_max_tokens=settings.llm.max_tokens,
            base_url=settings.llm.openai.base_url,
        )
    if provider == "ollama":
        return OllamaProvider(
            default_model=model,
            default_max_tokens=settings.llm.max_tokens,
            base_url=settings.llm.ollama.base_url,
        )
    raise RuntimeError(  # pragma: no cover - exhaustively matched above
        f"unknown LLM provider: {provider!r}",
    )


def _default_gateway(settings: CaesarSettings) -> LLMGateway:
    """Construct the gateway router (ADR-0026).

    Builds one provider gateway for the configured default, plus one
    per entry in ``settings.llm.task_routing``. The router wraps them
    so callers pass ``task="<name>"`` and the right provider answers.
    With an empty ``task_routing`` dict (the default) every task is
    served by the configured default — same behaviour as v1.0.
    """

    default = _build_provider(
        settings.llm.provider,
        model=settings.llm.model,
        settings=settings,
    )
    per_task: dict[str, LLMGateway] = {}
    for task_name, task_cfg in settings.llm.task_routing.items():
        per_task[task_name] = _build_provider(
            task_cfg.provider,
            model=task_cfg.model,
            settings=settings,
        )
    return TaskRouter(default=default, per_task=per_task)


def _default_ha(settings: CaesarSettings) -> HAClient | None:
    if settings.ha.url is None or settings.ha.token is None:
        return None
    return HAClient(
        url=settings.ha.url,
        token=settings.ha.token.get_secret_value(),
        timeout=settings.ha.timeout_seconds,
        verify_ssl=settings.ha.verify_ssl,
    )


def _default_bus(settings: CaesarSettings) -> Bus | None:
    """Construct the Bus when CAESAR_BUS__ENABLED is true; else ``None``.

    When ``CAESAR_BUS__AUTH__ENABLED`` is also set (ADR-0027), the
    bus is constructed with the NKEY signing material so cross-host
    workers authenticate.
    """

    if not settings.bus.enabled:
        return None
    auth: BusAuth | None = None
    if settings.bus.auth.enabled:
        auth = BusAuth(
            nkey_seed=(
                settings.bus.auth.nkey_seed.get_secret_value()
                if settings.bus.auth.nkey_seed is not None
                else None
            ),
            nkey_seed_path=settings.bus.auth.nkey_seed_path,
            user=settings.bus.auth.user,
        )
    return Bus(
        settings.bus.url,
        connect_timeout=settings.bus.connect_timeout,
        auth=auth,
    )


def _default_embedder(settings: CaesarSettings) -> Embedder:
    """Return the configured Embedder. Voyage when an API key is set;
    StubEmbedder otherwise so dev / test runs work without one."""

    if settings.semantic.voyage_api_key is not None:
        return VoyageEmbedder(
            api_key=settings.semantic.voyage_api_key.get_secret_value(),
            model=settings.semantic.model,
            dimension=settings.semantic.embedding_dim,
        )
    return StubEmbedder(dimension=settings.semantic.embedding_dim, model="stub-embedder")


def _build_inprocess_worker(
    name: str,
    *,
    bus: Bus,
    engine: AsyncEngine,
    settings: CaesarSettings,
    embedder: Embedder | None,
) -> Worker:
    """Construct one of the in-process workers from its config name."""

    if name == "memory_recall":
        return MemoryRecallWorker(
            bus,
            engine,
            default_limit=settings.legion.recall_default_limit,
            max_limit=settings.legion.recall_max_limit,
        )
    if name == "semantic_recall":
        # The worker searches ``semantic_chunks``, which is populated by
        # the SemanticIndexer — and that only runs when semantic.enabled.
        # An embedder alone isn't sufficient: a v1.9-only setup
        # (episodes_recall.enabled) builds an embedder but doesn't index
        # the chunks table, so the worker would silently return empty.
        if not settings.semantic.enabled or embedder is None:
            raise ValueError("semantic_recall worker requires CAESAR_SEMANTIC__ENABLED=true")
        return SemanticRecallWorker(
            bus,
            engine,
            embedder,
            default_limit=settings.semantic.top_k_default,
            max_limit=settings.semantic.top_k_max,
        )
    if name == "calculator":
        return CalculatorWorker(bus)
    if name == "web_search":
        client = WebSearchClient(
            searxng_url=settings.tools.web_search.searxng_url,
            timeout_seconds=settings.tools.web_search.timeout_seconds,
        )
        return WebSearchWorker(
            bus,
            client,
            default_limit=settings.tools.web_search.result_limit,
            max_limit=settings.tools.web_search.max_result_limit,
        )
    if name == "notify":
        if not settings.tools.notify.topic:
            raise ValueError(
                "notify worker requires CAESAR_TOOLS__NOTIFY__TOPIC",
            )
        notify_client = NotifyClient(
            base_url=settings.tools.notify.base_url,
            topic=settings.tools.notify.topic,
            token=(
                settings.tools.notify.token.get_secret_value()
                if settings.tools.notify.token is not None
                else None
            ),
            timeout_seconds=settings.tools.notify.timeout_seconds,
        )
        return NotifyWorker(
            bus,
            notify_client,
            default_priority=settings.tools.notify.default_priority,
        )
    if name == "calendar_read":
        if settings.tools.calendar.password is None:
            raise ValueError(
                "calendar_read worker requires CAESAR_TOOLS__CALENDAR__PASSWORD",
            )
        caldav_client = CalDAVClient(
            caldav_url=settings.tools.calendar.caldav_url,
            username=settings.tools.calendar.username,
            password=settings.tools.calendar.password.get_secret_value(),
            calendar_names=settings.tools.calendar.calendar_names or None,
        )
        return CalendarReadWorker(
            bus,
            caldav_client,
            default_limit=settings.tools.calendar.default_event_limit,
            max_limit=settings.tools.calendar.max_event_limit,
            default_range_days=settings.tools.calendar.default_range_days,
            max_range_days=settings.tools.calendar.max_range_days,
        )
    raise ValueError(f"unknown in-process worker: {name!r}")


def _default_policy(settings: CaesarSettings) -> Policy:
    """Build the configured Policy, or fall back to the deny-all stub.

    When ``CAESAR_POLICY__RULES_PATH`` is set, load it now and raise
    ``PolicyRulesError`` on any problem — the operator should learn
    about a broken rules file at startup, not at the first service call.
    """

    if settings.policy.rules_path is None:
        return DenyAllPolicy()
    rules = load_rules(settings.policy.rules_path)
    return AllowlistPolicy(rules)


def create_app(
    *,
    settings: CaesarSettings | None = None,
    gateway: LLMGateway | None = None,
    engine: AsyncEngine | None = None,
    ha: HAClient | None = None,
    policy: Policy | None = None,
    bus: Bus | None = None,
) -> FastAPI:
    """Build a Praetor FastAPI app, optionally with injected collaborators."""

    settings = settings or get_settings()
    configure_logging(settings.log)
    logger = get_logger("caesar.praetor")

    engine = engine if engine is not None else create_engine(settings.db.url, echo=settings.db.echo)
    gateway = gateway if gateway is not None else _default_gateway(settings)
    ha = ha if ha is not None else _default_ha(settings)
    policy = policy if policy is not None else _default_policy(settings)
    bus = bus if bus is not None else _default_bus(settings)
    audit_bus = AuditEventBus()
    audit = AuditLogger(
        engine,
        bus=audit_bus,
        max_string_chars=settings.memory.audit_max_string_chars,
    )
    settings_store = SettingsStore(engine)
    registry = WorkerRegistry(bus, audit=audit) if bus is not None else None
    sweeper = RetentionSweeper(
        engine,
        audit,
        retention_days=settings.memory.retention_days,
        interval_seconds=settings.memory.sweep_interval_seconds,
    )
    # v1.9 (ADR-0034): the summariser and the auto-recall path both
    # need an Embedder, so build it whenever any of the three features
    # needs one — not only when v0.4 semantic recall is enabled.
    needs_embedder = (
        settings.semantic.enabled
        or settings.memory.episodes_summarise.enabled
        or settings.memory.episodes_recall.enabled
    )
    embedder: Embedder | None = _default_embedder(settings) if needs_embedder else None
    semantic_indexer: SemanticIndexer | None = None
    if embedder is not None and settings.semantic.enabled:
        semantic_indexer = SemanticIndexer(
            engine,
            embedder,
            event_types=settings.semantic.indexed_event_types,
            interval_seconds=settings.semantic.indexer_interval_seconds,
        )
    # v1.8 (ADR-0033): facts store is cheap to construct (just an engine
    # wrapper); always attach it. The chat route + ProactiveRunner check
    # the inject toggle before reading.
    facts_store = FactsStore(
        engine,
        audit,
        halflife_days=settings.memory.facts_importance.halflife_days,
        edit_weight_scale=settings.memory.facts_importance.edit_weight_scale,
    )
    memory_extractor: MemoryExtractor | None = None
    if settings.memory.facts_extract.enabled:
        memory_extractor = MemoryExtractor(
            engine,
            gateway,
            facts_store,
            interval_seconds=settings.memory.facts_extract.interval_seconds,
            batch_size=settings.memory.facts_extract.batch_size,
        )
    # v1.9 (ADR-0034): episodes store is cheap (engine wrapper); attach
    # it whenever any v1.9 feature is enabled. The summariser writes
    # through it; the recaller reads from it.
    episodes_store: EpisodesStore | None = None
    memory_summariser: MemorySummariser | None = None
    episode_recaller: EpisodeRecaller | None = None
    if settings.memory.episodes_summarise.enabled or settings.memory.episodes_recall.enabled:
        episodes_store = EpisodesStore(engine, audit)
        if settings.memory.episodes_summarise.enabled and embedder is not None:
            memory_summariser = MemorySummariser(
                engine,
                gateway,
                embedder,
                episodes_store,
                audit,
                interval_seconds=settings.memory.episodes_summarise.interval_seconds,
                batch_size=settings.memory.episodes_summarise.batch_size,
            )
        if settings.memory.episodes_recall.enabled and embedder is not None:
            recall_cfg = settings.memory.episodes_recall
            episode_recaller = EpisodeRecaller(
                episodes_store,
                embedder,
                audit,
                top_k=recall_cfg.top_k,
                similarity_threshold=recall_cfg.similarity_threshold,
                max_age_days=recall_cfg.max_age_days,
                halflife_days=recall_cfg.halflife_days,
                recall_weight_scale=recall_cfg.recall_weight_scale,
            )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        workers: list[Worker] = []
        if bus is not None:
            await bus.connect()
        if registry is not None:
            await registry.start()
        if bus is not None:
            for name in settings.legion.inprocess_workers:
                worker = _build_inprocess_worker(
                    name, bus=bus, engine=engine, settings=settings, embedder=embedder
                )
                await worker.start()
                workers.append(worker)
            # ADR-0035: out-of-tree plugin workers discovered via the
            # ``caesar.plugins`` entry-point group. Loaded after the
            # in-process workers so collisions are detected against the
            # already-attached set.
            existing_capabilities: set[str] = set()
            for w in workers:
                existing_capabilities.update(w.capabilities)
            plugin_outcomes = await load_plugins_with_outcomes(
                bus=bus,
                audit=audit,
                gateway=gateway,
                settings=settings,
                existing_worker_ids=[w.worker_id for w in workers],
                existing_capabilities=existing_capabilities,
            )
            plugin_tools: list[ToolDefinition] = []
            loaded_plugin_ids: list[str] = []
            rejected_plugins: list[dict[str, str | None]] = []
            for outcome in plugin_outcomes:
                if outcome.worker is None or outcome.manifest is None:
                    rejected_plugins.append(
                        {
                            "entry_point": outcome.entry_point_name,
                            "reason": outcome.reason,
                        }
                    )
                    continue
                await outcome.worker.start()
                workers.append(outcome.worker)
                plugin_tools.extend(outcome.manifest.tool_definitions)
                loaded_plugin_ids.append(outcome.manifest.worker_id)
            app.state.plugin_tool_definitions = plugin_tools
            if plugin_outcomes:
                logger.info(
                    "praetor.plugins_loaded",
                    loaded=len(loaded_plugin_ids),
                    rejected=len(rejected_plugins),
                    tools=len(plugin_tools),
                    worker_ids=loaded_plugin_ids,
                    rejections=rejected_plugins or None,
                )
        elif settings.legion.inprocess_workers:
            logger.warning(
                "praetor.inprocess_workers_skipped",
                reason="bus disabled",
                workers=settings.legion.inprocess_workers,
            )
        sweeper.start_background()
        if semantic_indexer is not None:
            semantic_indexer.start_background()
        if memory_extractor is not None:
            memory_extractor.start_background()
        if memory_summariser is not None:
            memory_summariser.start_background()
        scheduler: Scheduler | None = None
        ha_driver: HAEventDriver | None = None
        webhook_dispatcher: WebhookDispatcher | None = None
        triggers_path = settings.proactive.resolved_path
        if triggers_path is not None:
            if (
                settings.proactive.triggers_path is None
                and settings.proactive.schedules_path is not None
            ):
                logger.warning(
                    "praetor.proactive_deprecated_env",
                    message=(
                        "CAESAR_PROACTIVE__SCHEDULES_PATH is deprecated; "
                        "rename to CAESAR_PROACTIVE__TRIGGERS_PATH."
                    ),
                )
            triggers_config = load_triggers(triggers_path)
            runner = ProactiveRunner(
                gateway=gateway,
                ha=ha,
                policy=policy,
                audit=audit,
                registry=registry,
                settings_store=settings_store,
                default_model=settings.llm.model,
                default_prompt=settings.llm.system_prompt,
                facts_store=facts_store,
                facts_inject_enabled=settings.memory.facts_inject.enabled,
                facts_max=settings.memory.facts_inject.max_facts,
                facts_max_chars=settings.memory.facts_inject.max_chars,
                episode_recaller=episode_recaller,
                episode_recall_enabled=settings.memory.episodes_recall.enabled,
                episode_recall_max_chars=settings.memory.episodes_recall.max_chars,
                plugin_tools=list(app.state.plugin_tool_definitions),
            )
            scheduler = Scheduler(
                triggers_config.triggers,
                runner.fire,
                audit=audit,
            )
            await scheduler.start()
            if ha is not None:
                ha_driver = HAEventDriver(
                    triggers_config.triggers,
                    ha=ha,
                    runner=runner,
                    audit=audit,
                )
                if ha_driver.armed_count > 0:
                    await ha_driver.start()
                else:
                    ha_driver = None
            webhook_dispatcher = WebhookDispatcher(
                triggers_config.triggers,
                runner=runner,
                audit=audit,
            )
            if webhook_dispatcher.armed_count > 0:
                await webhook_dispatcher.announce()
                app.state.webhook_dispatcher = webhook_dispatcher
            else:
                webhook_dispatcher = None
            logger.info(
                "praetor.proactive_started",
                triggers_path=str(triggers_path),
                schedule_armed=scheduler.armed_count,
                ha_armed=ha_driver.armed_count if ha_driver is not None else 0,
                webhook_armed=(
                    webhook_dispatcher.armed_count if webhook_dispatcher is not None else 0
                ),
            )
        app.state.metrics_collector = register_app_collector(app)
        app.state.tracing_provider = setup_tracing(app, engine)
        logger.info(
            "praetor.startup",
            version=__version__,
            model=settings.llm.model,
            ha_configured=ha is not None,
            policy=type(policy).__name__,
            bus_enabled=bus is not None,
            inprocess_workers=[w.worker_id for w in workers],
            retention_days=settings.memory.retention_days,
        )
        warn_if_lan_bind_without_token(settings)

        try:
            yield
        finally:
            if webhook_dispatcher is not None:
                await webhook_dispatcher.stop()
                app.state.webhook_dispatcher = None
            if ha_driver is not None:
                await ha_driver.stop()
            if scheduler is not None:
                await scheduler.stop()
            if memory_summariser is not None:
                await memory_summariser.stop_background()
            if memory_extractor is not None:
                await memory_extractor.stop_background()
            if semantic_indexer is not None:
                await semantic_indexer.stop_background()
            await sweeper.stop_background()
            for worker in reversed(workers):
                await worker.stop()
            if registry is not None:
                await registry.stop()
            if bus is not None:
                await bus.close()
            if ha is not None:
                await ha.aclose()
            shutdown_tracing(getattr(app.state, "tracing_provider", None))
            await engine.dispose()
            collector = getattr(app.state, "metrics_collector", None)
            if collector is not None:
                unregister_collector(collector)
            logger.info("praetor.shutdown")

    app = FastAPI(
        title="CAESAR Praetor",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.gateway = gateway
    app.state.ha = ha
    app.state.policy = policy
    app.state.audit = audit
    app.state.bus = bus
    app.state.registry = registry
    app.state.sweeper = sweeper
    app.state.embedder = embedder
    app.state.semantic_indexer = semantic_indexer
    app.state.audit_bus = audit_bus
    app.state.settings_store = settings_store
    # v1.8 (ADR-0033): facts store always present so the /v1/chat route
    # can use it via dependency injection. Toggle is at the memory.facts_inject
    # level, not here.
    app.state.facts_store = facts_store
    # v1.9 (ADR-0034): episodes store + recaller only present when the
    # operator opts in (summarise or recall enabled). The chat route
    # checks recall_cfg.enabled before reading.
    app.state.episodes_store = episodes_store
    app.state.episode_recaller = episode_recaller
    app.state.login_rate_limiter = LoginRateLimiter()
    # SR-007 fu: per-cookie session records. The auth dependency
    # looks rows up on every request and rejects revoked ones.
    from caesar.praetor.dashboard.sessions import SessionStore as _SessionStore

    app.state.session_store = _SessionStore(engine, audit)
    # ADR-0032: webhook dispatcher is populated by the lifespan when
    # triggers.yaml has at least one armed webhook trigger. Default
    # None gives the /v1/hook/* route a stable 404 contract.
    app.state.webhook_dispatcher = None
    # ADR-0035 v2.0 PR2: list of LLM-visible plugin tools. Populated by
    # the lifespan from loaded plugin manifests; default empty so the
    # chat route can always read it via dependency injection.
    app.state.plugin_tool_definitions = []

    app.middleware("http")(request_id_middleware)
    app.middleware("http")(dashboard_security_headers_middleware)
    app.middleware("http")(api_token_middleware(settings))
    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(devices.router)
    app.include_router(metrics_route.router)
    app.include_router(webhook.router)
    app.state.metrics_collector = None
    if settings.dashboard.token is not None:
        app.include_router(build_dashboard_router())
        app.mount(
            "/dashboard/static",
            StaticFiles(directory=DASHBOARD_STATIC_DIR),
            name="dashboard-static",
        )
    return app
