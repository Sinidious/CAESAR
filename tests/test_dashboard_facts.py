"""Tests for the v1.8 facts dashboard page (ADR-0033 §5)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import (
    CaesarSettings,
    DashboardSettings,
    DatabaseSettings,
    LLMSettings,
    LogSettings,
)
from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, personal_facts
from caesar.memory.facts import FactsStore
from caesar.praetor.app import create_app
from caesar.praetor.dashboard.auth import derive_signing_key, make_session_cookie

DASHBOARD_TOKEN = "shared-token-for-facts-tests"


def _signed_cookie() -> str:
    settings = DashboardSettings(token=SecretStr(DASHBOARD_TOKEN))
    return make_session_cookie(derive_signing_key(settings))


def _settings(db_url: str) -> CaesarSettings:
    return CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=SecretStr("sk-test")),
        log=LogSettings(format="console", level="DEBUG"),
        dashboard=DashboardSettings(
            token=SecretStr(DASHBOARD_TOKEN),
            cookie_max_age_seconds=60,
        ),
    )


@pytest.fixture
async def dashboard_client(
    db_url: str, engine: AsyncEngine, fake_gateway
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings=_settings(db_url), gateway=fake_gateway, engine=engine)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        app.router.lifespan_context(app),
    ):
        yield ac


@pytest.fixture
async def store(engine: AsyncEngine) -> AsyncIterator[FactsStore]:
    audit = AuditLogger(engine, max_string_chars=4096)
    yield FactsStore(engine, audit)


# --- auth ---------------------------------------------------------------


async def test_facts_page_requires_auth(dashboard_client: AsyncClient) -> None:
    r = await dashboard_client.get("/dashboard/facts")
    assert r.status_code == 401


async def test_facts_edit_requires_auth(dashboard_client: AsyncClient) -> None:
    r = await dashboard_client.post("/dashboard/facts/1/edit", data={"value": "x"})
    assert r.status_code == 401


async def test_facts_delete_requires_auth(dashboard_client: AsyncClient) -> None:
    r = await dashboard_client.post("/dashboard/facts/1/delete")
    assert r.status_code == 401


# --- list view ---------------------------------------------------------


async def test_facts_page_renders_empty_state(dashboard_client: AsyncClient) -> None:
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.get("/dashboard/facts")
    assert r.status_code == 200
    assert "What CAESAR has remembered about you" in r.text
    assert "Nothing yet" in r.text


async def test_facts_page_renders_existing_facts(
    dashboard_client: AsyncClient, store: FactsStore
) -> None:
    await store.upsert(key="dog.name", value="Beans")
    await store.upsert(key="spouse.name", value="Alice")

    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.get("/dashboard/facts")
    assert r.status_code == 200
    assert "dog.name" in r.text
    assert "Beans" in r.text
    assert "spouse.name" in r.text
    assert "Alice" in r.text


async def test_facts_page_includes_facts_nav_link(
    dashboard_client: AsyncClient,
) -> None:
    """The facts page is reachable from every authed dashboard page."""

    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.get("/dashboard")
    assert r.status_code == 200
    assert "/dashboard/facts" in r.text


# --- edit ---------------------------------------------------------------


async def test_facts_edit_updates_value(
    dashboard_client: AsyncClient, engine: AsyncEngine, store: FactsStore
) -> None:
    fact = await store.upsert(key="dog.name", value="Beans")
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.post(
        f"/dashboard/facts/{fact.id}/edit",
        data={"value": "Bowser", "confidence": "0.8"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard/facts"

    updated = await store.get("dog.name")
    assert updated is not None
    assert updated.value == "Bowser"
    assert updated.confidence == 0.8


async def test_facts_edit_emits_user_edited_audit_row(
    dashboard_client: AsyncClient, engine: AsyncEngine, store: FactsStore
) -> None:
    fact = await store.upsert(key="dog.name", value="Beans")
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    await dashboard_client.post(
        f"/dashboard/facts/{fact.id}/edit",
        data={"value": "Bowser"},
        follow_redirects=False,
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(select(audit_log.c.event_type, audit_log.c.payload))).all()
    types = [r.event_type for r in rows]
    assert "memory.fact.user_edited" in types


async def test_facts_edit_clamps_confidence_out_of_range(
    dashboard_client: AsyncClient, store: FactsStore
) -> None:
    """Form-submitted confidence > 1.0 ⇒ stored as 1.0 (route clamps)."""

    fact = await store.upsert(key="dog.name", value="Beans")
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    await dashboard_client.post(
        f"/dashboard/facts/{fact.id}/edit",
        data={"value": "Beans", "confidence": "5.0"},
        follow_redirects=False,
    )
    updated = await store.get("dog.name")
    assert updated is not None
    assert updated.confidence == 1.0


async def test_facts_edit_rejects_empty_value(
    dashboard_client: AsyncClient, store: FactsStore
) -> None:
    fact = await store.upsert(key="dog.name", value="Beans")
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.post(
        f"/dashboard/facts/{fact.id}/edit",
        data={"value": "   "},
        follow_redirects=False,
    )
    assert r.status_code == 400


async def test_facts_edit_missing_id_404(dashboard_client: AsyncClient) -> None:
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.post(
        "/dashboard/facts/9999/edit",
        data={"value": "x"},
        follow_redirects=False,
    )
    assert r.status_code == 404


# --- delete -------------------------------------------------------------


async def test_facts_delete_removes_row(
    dashboard_client: AsyncClient, engine: AsyncEngine, store: FactsStore
) -> None:
    fact = await store.upsert(key="dog.name", value="Beans")
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.post(
        f"/dashboard/facts/{fact.id}/delete",
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard/facts"
    async with engine.connect() as conn:
        rows = list(await conn.execute(select(personal_facts)))
    assert rows == []


async def test_facts_delete_emits_user_deleted_audit_row(
    dashboard_client: AsyncClient, engine: AsyncEngine, store: FactsStore
) -> None:
    fact = await store.upsert(key="dog.name", value="Beans")
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    await dashboard_client.post(
        f"/dashboard/facts/{fact.id}/delete",
        follow_redirects=False,
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(select(audit_log.c.event_type, audit_log.c.payload))).all()
    types = [r.event_type for r in rows]
    assert "memory.fact.user_deleted" in types
    # The plain "memory.fact.deleted" row is NOT emitted from the
    # user_delete path — the timeline distinguishes operator deletes
    # from system deletes (#149 audit-row contract).
    assert "memory.fact.deleted" not in types


async def test_facts_delete_missing_id_404(dashboard_client: AsyncClient) -> None:
    dashboard_client.cookies.set("caesar_dashboard", _signed_cookie())
    r = await dashboard_client.post(
        "/dashboard/facts/9999/delete",
        follow_redirects=False,
    )
    assert r.status_code == 404
