"""Lifespan-level integration tests for the plugin loader.

The unit-level loader tests (``test_plugins_loader.py``) feed
synthetic EntryPoints directly into ``load_plugins``. These tests
prove the *wiring*: ``create_app`` discovers plugins via the
``importlib.metadata`` machinery during lifespan startup, registers
them alongside in-process workers, and tears them down cleanly on
shutdown.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, ClassVar

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import (
    BusSettings,
    CaesarSettings,
    DatabaseSettings,
    LegionSettings,
    LLMSettings,
    LogSettings,
    PluginsSettings,
)
from caesar.legion.protocol import TaskDispatch
from caesar.legion.worker import Worker
from caesar.plugins import PluginContext, plugin
from tests.fakebus import find_nats_binary


class _StartTracker:
    """Tracks worker.start() / .stop() invocations across the lifespan."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []


_TRACKER = _StartTracker()


class _LifespanWorker(Worker):
    worker_id: ClassVar[str] = "lifespan_plugin"
    capabilities: ClassVar[list[str]] = ["test.lifespan_plugin"]
    version: ClassVar[str] = "0.1.0"

    async def start(self) -> None:
        _TRACKER.started.append(self.worker_id)
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        _TRACKER.stopped.append(self.worker_id)

    async def handle(self, task: TaskDispatch) -> dict[str, object]:  # pragma: no cover
        return {"ok": True}


@plugin(
    worker_id="lifespan_plugin",
    capabilities=["test.lifespan_plugin"],
    version="0.1.0",
    requires_caesar=">=0.1,<2",
)
def build_lifespan_plugin(ctx: PluginContext) -> Worker:
    return _LifespanWorker(ctx.bus)


@pytest.fixture(autouse=True)
def _reset_tracker() -> None:
    _TRACKER.started.clear()
    _TRACKER.stopped.clear()


@pytest.fixture
def nats_or_skip() -> str:
    """Local skip — these tests need a live nats-server to exercise the
    bus-enabled lifespan path."""

    binary = find_nats_binary()
    if binary is None:
        pytest.skip("nats-server not on PATH; install it to run bus tests.")
    return binary


async def test_create_app_lifespan_with_bus_disabled_skips_plugins(
    settings: CaesarSettings,
    engine: AsyncEngine,
    fake_gateway: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plugins live in the bus-enabled branch. With bus disabled, the
    loader is never invoked and no plugin workers start — but
    create_app must still come up cleanly."""

    called = False

    def _spy_entry_points(*args: object, **kwargs: object) -> list[object]:
        nonlocal called
        called = True
        return []

    monkeypatch.setattr("caesar.plugins.loader.entry_points", _spy_entry_points)

    from caesar.praetor.app import create_app

    app = create_app(settings=settings, gateway=fake_gateway, engine=engine)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        app.router.lifespan_context(app),
    ):
        # Sanity-check the app is alive.
        response = await ac.get("/healthz")
        assert response.status_code == 200

    assert _TRACKER.started == []
    assert _TRACKER.stopped == []
    # And the loader's entry_points() was never reached on this branch.
    assert called is False


async def test_create_app_lifespan_loads_and_unloads_plugin(
    db_url: str,
    engine: AsyncEngine,
    fake_gateway: Any,
    monkeypatch: pytest.MonkeyPatch,
    nats_or_skip: str,
) -> None:
    """End-to-end: a synthetic entry point in the ``caesar.plugins`` group
    is loaded during create_app lifespan, started, and stopped on
    shutdown — alongside in-process workers."""

    from importlib.metadata import EntryPoint

    from tests.fakebus import spawn_nats

    # Bring up a single-host nats-server for the duration of the test.
    nats_gen = spawn_nats(nats_or_skip)
    nats_url = next(nats_gen)
    try:
        settings = CaesarSettings(
            db=DatabaseSettings(url=db_url),
            llm=LLMSettings(api_key=None, model="fake-model", system_prompt="."),
            log=LogSettings(format="console", level="DEBUG"),
            bus=BusSettings(enabled=True, url=nats_url),
            # Empty in-process worker list so the only worker is the plugin.
            legion=LegionSettings(inprocess_workers=[]),
            plugins=PluginsSettings(enabled=True),
        )

        ep = EntryPoint(
            name="lifespan_plugin",
            value="tests.test_plugins_app:build_lifespan_plugin",
            group="caesar.plugins",
        )
        monkeypatch.setattr(
            "caesar.plugins.loader.entry_points",
            lambda group: [ep] if group == "caesar.plugins" else [],
        )

        from caesar.praetor.app import create_app

        app = create_app(settings=settings, gateway=fake_gateway, engine=engine)
        transport = ASGITransport(app=app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as ac,
            app.router.lifespan_context(app),
        ):
            response = await ac.get("/healthz")
            assert response.status_code == 200
            # Plugin was started.
            assert _TRACKER.started == ["lifespan_plugin"]

        # Plugin was stopped during shutdown.
        assert _TRACKER.stopped == ["lifespan_plugin"]
    finally:
        # Drain the generator so the nats-server process is reaped.
        for _ in nats_gen:
            pass


async def _consume(gen: AsyncIterator[None]) -> None:  # pragma: no cover - helper
    async for _ in gen:
        pass
