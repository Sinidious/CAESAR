"""Tests for the dashboard session store + revoke endpoints (SR-007 fu)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import (
    CaesarSettings,
    DashboardSettings,
    DatabaseSettings,
    LLMSettings,
    LogSettings,
)
from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, dashboard_sessions
from caesar.praetor.app import create_app
from caesar.praetor.dashboard.sessions import (
    TOUCH_COALESCE_SECONDS,
    SessionStore,
    hash_user_agent,
)

DASHBOARD_TOKEN = "shared-token-for-session-tests"


def _settings(db_url: str) -> CaesarSettings:
    return CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=SecretStr("sk-test")),
        log=LogSettings(format="console", level="DEBUG"),
        dashboard=DashboardSettings(token=SecretStr(DASHBOARD_TOKEN)),
    )


@pytest.fixture
async def audit(engine: AsyncEngine) -> AsyncIterator[AuditLogger]:
    yield AuditLogger(engine, max_string_chars=4096)


@pytest.fixture
async def store(engine: AsyncEngine, audit: AuditLogger) -> AsyncIterator[SessionStore]:
    yield SessionStore(engine, audit)


@pytest.fixture
async def dashboard_app(db_url: str, engine: AsyncEngine, fake_gateway):
    return create_app(settings=_settings(db_url), gateway=fake_gateway, engine=engine)


@pytest.fixture
async def client(dashboard_app) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=dashboard_app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        dashboard_app.router.lifespan_context(dashboard_app),
    ):
        yield ac


async def _login(client: AsyncClient) -> None:
    r = await client.post(
        "/dashboard/login",
        data={"token": DASHBOARD_TOKEN},
        follow_redirects=False,
    )
    assert r.status_code == 303


# --- hash_user_agent --------------------------------------------------


def test_hash_user_agent_returns_none_for_empty() -> None:
    assert hash_user_agent(None) is None
    assert hash_user_agent("") is None
    assert hash_user_agent("   ") is None


def test_hash_user_agent_is_stable() -> None:
    a = hash_user_agent("Mozilla/5.0")
    b = hash_user_agent("Mozilla/5.0")
    assert a == b
    assert a != hash_user_agent("Chrome/120")
    assert a is not None
    assert len(a) == 64  # sha256 hex


# --- SessionStore: create / get / list_active -------------------------


async def test_create_session_emits_audit_and_returns_row(
    engine: AsyncEngine, store: SessionStore
) -> None:
    session = await store.create(source_ip="192.168.1.10", user_agent="Mozilla/5.0")
    assert session.source_ip == "192.168.1.10"
    assert session.user_agent_hash is not None and len(session.user_agent_hash) == 64
    assert session.revoked_at is None

    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(audit_log.c.payload).where(
                    audit_log.c.event_type == "dashboard.session.created"
                )
            )
        ).all()
    assert len(rows) == 1
    payload = rows[0].payload
    assert payload["session_id"] == session.id


async def test_get_returns_none_for_missing(store: SessionStore) -> None:
    assert await store.get("nope-not-a-real-uuid") is None


async def test_list_active_orders_by_last_seen_desc(
    engine: AsyncEngine, store: SessionStore
) -> None:
    first = await store.create(source_ip="1.1.1.1", user_agent="A")
    second = await store.create(source_ip="2.2.2.2", user_agent="B")
    third = await store.create(source_ip="3.3.3.3", user_agent="C")
    # The newest insertion has the latest last_seen_at.
    rows = await store.list_active()
    assert [r.id for r in rows] == [third.id, second.id, first.id]


# --- SessionStore: revoke ---------------------------------------------


async def test_revoke_flips_revoked_at_and_audits(
    engine: AsyncEngine, store: SessionStore
) -> None:
    session = await store.create(source_ip="1.1.1.1", user_agent="A")
    assert await store.revoke(session.id, reason="operator") is True
    refreshed = await store.get(session.id)
    assert refreshed is not None
    assert refreshed.revoked_at is not None
    assert refreshed.revoked_reason == "operator"

    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(audit_log.c.payload).where(
                    audit_log.c.event_type == "dashboard.session.revoked"
                )
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].payload["session_id"] == session.id
    assert rows[0].payload["reason"] == "operator"


async def test_revoke_is_idempotent_no_double_audit(
    engine: AsyncEngine, store: SessionStore
) -> None:
    session = await store.create(source_ip="1.1.1.1", user_agent="A")
    assert await store.revoke(session.id) is True
    # Second revoke is a no-op.
    assert await store.revoke(session.id) is False

    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(audit_log).where(
                    audit_log.c.event_type == "dashboard.session.revoked"
                )
            )
        ).all()
    assert len(rows) == 1


async def test_revoke_returns_false_for_unknown(store: SessionStore) -> None:
    assert await store.revoke("unknown-uuid") is False


async def test_revoke_all_except_keeps_one(
    engine: AsyncEngine, store: SessionStore
) -> None:
    keep = await store.create(source_ip="1.1.1.1", user_agent="A")
    a = await store.create(source_ip="2.2.2.2", user_agent="B")
    b = await store.create(source_ip="3.3.3.3", user_agent="C")
    revoked = await store.revoke_all_except(keep.id)
    assert revoked == 2

    refreshed_keep = await store.get(keep.id)
    assert refreshed_keep is not None and refreshed_keep.revoked_at is None
    for sid in (a.id, b.id):
        refreshed = await store.get(sid)
        assert refreshed is not None
        assert refreshed.revoked_at is not None
        assert refreshed.revoked_reason == "revoke_all"


# --- SessionStore: touch ----------------------------------------------


async def test_touch_no_ops_when_recent(
    engine: AsyncEngine, store: SessionStore
) -> None:
    session = await store.create(source_ip="1.1.1.1", user_agent="A")
    original = session.last_seen_at
    await store.touch(session.id)
    refreshed = await store.get(session.id)
    assert refreshed is not None
    # Within the coalesce window — last_seen_at not bumped.
    assert refreshed.last_seen_at == original


async def test_touch_bumps_when_outside_coalesce_window(
    engine: AsyncEngine, store: SessionStore
) -> None:
    session = await store.create(source_ip="1.1.1.1", user_agent="A")
    # Backdate the last_seen_at past the coalesce window so the next
    # touch is allowed to bump it.
    async with engine.begin() as conn:
        past = datetime.now(UTC) - timedelta(seconds=TOUCH_COALESCE_SECONDS + 10)
        await conn.execute(
            update(dashboard_sessions)
            .where(dashboard_sessions.c.id == session.id)
            .values(last_seen_at=past)
        )
    await store.touch(session.id)
    refreshed = await store.get(session.id)
    assert refreshed is not None
    # Bumped.
    assert refreshed.last_seen_at > session.last_seen_at - timedelta(seconds=1)


async def test_touch_skips_revoked_sessions(
    engine: AsyncEngine, store: SessionStore
) -> None:
    session = await store.create(source_ip="1.1.1.1", user_agent="A")
    await store.revoke(session.id)
    async with engine.begin() as conn:
        past = datetime.now(UTC) - timedelta(seconds=TOUCH_COALESCE_SECONDS + 10)
        await conn.execute(
            update(dashboard_sessions)
            .where(dashboard_sessions.c.id == session.id)
            .values(last_seen_at=past)
        )
    await store.touch(session.id)
    refreshed = await store.get(session.id)
    assert refreshed is not None
    # Revoked rows don't get touched, so last_seen_at stays old.
    assert refreshed.last_seen_at < datetime.now(UTC) - timedelta(seconds=30)


# --- SessionStore: retention ------------------------------------------


async def test_delete_revoked_older_than_prunes(
    engine: AsyncEngine, store: SessionStore
) -> None:
    fresh = await store.create(source_ip="1.1.1.1", user_agent="A")
    old = await store.create(source_ip="2.2.2.2", user_agent="B")
    await store.revoke(old.id)
    # Backdate the revoke to past the retention window.
    async with engine.begin() as conn:
        long_ago = datetime.now(UTC) - timedelta(days=400)
        await conn.execute(
            update(dashboard_sessions)
            .where(dashboard_sessions.c.id == old.id)
            .values(revoked_at=long_ago)
        )
    removed = await store.delete_revoked_older_than(days=90)
    assert removed == 1
    assert await store.get(old.id) is None
    assert await store.get(fresh.id) is not None


async def test_delete_revoked_zero_days_is_noop(
    engine: AsyncEngine, store: SessionStore
) -> None:
    assert await store.delete_revoked_older_than(days=0) == 0


# --- End-to-end via the dashboard router -------------------------------


async def test_login_creates_session_row(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    await _login(client)
    async with engine.connect() as conn:
        rows = (await conn.execute(select(dashboard_sessions))).all()
    assert len(rows) == 1
    assert rows[0].revoked_at is None


async def test_logout_revokes_the_session_row(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    await _login(client)
    r = await client.post("/dashboard/logout", follow_redirects=False)
    assert r.status_code == 303
    async with engine.connect() as conn:
        rows = (await conn.execute(select(dashboard_sessions))).all()
    assert len(rows) == 1
    assert rows[0].revoked_at is not None
    assert rows[0].revoked_reason == "logout"


async def test_protected_route_401s_after_session_revoked(
    client: AsyncClient, engine: AsyncEngine, audit: AuditLogger
) -> None:
    """The whole point of SR-007 fu: a revoked row 401s every
    subsequent request even though the cookie's signature is still
    valid."""

    await _login(client)
    # Live cookie works.
    r = await client.get("/dashboard")
    assert r.status_code == 200

    # Revoke server-side by hand.
    store = SessionStore(engine, audit)
    sessions = await store.list_active()
    assert len(sessions) == 1
    await store.revoke(sessions[0].id, reason="test")

    # Same cookie, same request — now 401.
    r = await client.get("/dashboard")
    assert r.status_code == 401


async def test_sessions_page_lists_active_and_revoked(
    client: AsyncClient,
) -> None:
    await _login(client)
    r = await client.get("/dashboard/sessions")
    assert r.status_code == 200
    assert "Active dashboard sessions" in r.text
    assert "(this browser)" in r.text


async def test_revoke_via_sessions_page_logs_current_out(
    client: AsyncClient, engine: AsyncEngine, audit: AuditLogger
) -> None:
    await _login(client)
    store = SessionStore(engine, audit)
    sessions = await store.list_active()
    target = sessions[0]

    # POST the revoke endpoint for the current session.
    r = await client.post(
        f"/dashboard/sessions/{target.id}/revoke",
        follow_redirects=False,
    )
    # The redirect itself goes through; the *next* request is what 401s.
    assert r.status_code in (303, 401)
    r = await client.get("/dashboard")
    assert r.status_code == 401


async def test_revoke_all_keeps_current_session_alive(
    client: AsyncClient, engine: AsyncEngine, audit: AuditLogger
) -> None:
    # Create one session via the API.
    await _login(client)
    # Create two more sessions out-of-band.
    store = SessionStore(engine, audit)
    other_a = await store.create(source_ip="other-a", user_agent="A")
    other_b = await store.create(source_ip="other-b", user_agent="B")

    r = await client.post("/dashboard/sessions/revoke-all", follow_redirects=False)
    assert r.status_code == 303

    # The current session still authenticates.
    r = await client.get("/dashboard")
    assert r.status_code == 200

    # The other two are revoked.
    for sid in (other_a.id, other_b.id):
        refreshed = await store.get(sid)
        assert refreshed is not None
        assert refreshed.revoked_at is not None


async def test_unknown_session_id_is_rejected(
    client: AsyncClient, engine: AsyncEngine, audit: AuditLogger
) -> None:
    """A cookie signed with a real key but pointing at a deleted row
    still 401s — important so DELETE FROM dashboard_sessions can be
    used as a nuclear logout."""

    await _login(client)
    # Delete the row server-side.
    async with engine.begin() as conn:
        await conn.execute(dashboard_sessions.delete())
    r = await client.get("/dashboard")
    assert r.status_code == 401


# Silence imports the linter doesn't see used:
_ = (asyncio, json)
