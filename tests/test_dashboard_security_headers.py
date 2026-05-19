"""Tests for the dashboard security headers (SR-010)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import (
    CaesarSettings,
    DashboardSettings,
    DatabaseSettings,
    LLMSettings,
    LogSettings,
)
from caesar.praetor.app import create_app
from caesar.praetor.dashboard.auth import derive_signing_key, make_session_cookie

DASHBOARD_TOKEN = "the-token"


def _settings(db_url: str) -> CaesarSettings:
    return CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=SecretStr("sk-test")),
        log=LogSettings(format="console", level="DEBUG"),
        dashboard=DashboardSettings(token=SecretStr(DASHBOARD_TOKEN)),
    )


@pytest.fixture
async def app(db_url: str, engine: AsyncEngine, fake_gateway):
    return create_app(settings=_settings(db_url), gateway=fake_gateway, engine=engine)


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        app.router.lifespan_context(app),
    ):
        yield ac


async def test_dashboard_login_has_security_headers(client: AsyncClient) -> None:
    r = await client.get("/dashboard/login")
    assert r.status_code == 200
    csp = r.headers.get("Content-Security-Policy")
    assert csp is not None
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


async def test_dashboard_home_has_security_headers(client: AsyncClient) -> None:
    settings = DashboardSettings(token=SecretStr(DASHBOARD_TOKEN))
    client.cookies.set(
        "caesar_dashboard",
        make_session_cookie(derive_signing_key(settings)),
    )
    r = await client.get("/dashboard")
    assert r.status_code == 200
    assert "Content-Security-Policy" in r.headers


async def test_non_dashboard_route_does_not_get_csp(client: AsyncClient) -> None:
    """SR-010 is scoped to /dashboard/*; /v1/* and /metrics stay unchanged."""

    r = await client.get("/healthz")
    assert r.status_code == 200
    assert "Content-Security-Policy" not in r.headers


async def test_metrics_endpoint_does_not_get_csp(client: AsyncClient) -> None:
    r = await client.get("/metrics")
    assert r.status_code == 200
    assert "Content-Security-Policy" not in r.headers


# --- SR-010 follow-up: vendored htmx, tightened CSP --------------------


async def test_csp_script_src_is_self_only(client: AsyncClient) -> None:
    """SR-010 fu: after vendoring htmx, ``script-src`` no longer needs unpkg."""

    r = await client.get("/dashboard/login")
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp
    assert "unpkg" not in csp


async def test_login_page_loads_htmx_locally(client: AsyncClient) -> None:
    r = await client.get("/dashboard/login")
    body = r.text
    assert "/dashboard/static/htmx.min.js" in body
    assert "unpkg.com" not in body


async def test_vendored_htmx_is_served(client: AsyncClient) -> None:
    """The static-files mount returns the vendored bundle on the same
    path the dashboard template references."""

    r = await client.get("/dashboard/static/htmx.min.js")
    assert r.status_code == 200
    # The file is the upstream htmx 2.0.4 minified release; not empty
    # and shouldn't contain the unpkg landing page if a redirect ever
    # happened.
    assert len(r.content) > 1024
    assert b"htmx" in r.content.lower()


def test_vendored_htmx_sha384_matches_upstream() -> None:
    """Pin the SHA-384 so a careless replacement of the static file
    can't silently land. Hash is the same one upstream publishes in
    the unpkg integrity attribute for htmx 2.0.4."""

    import base64
    import hashlib
    from pathlib import Path

    from caesar.praetor.dashboard.routes import STATIC_DIR

    htmx_path = STATIC_DIR / "htmx.min.js"
    assert htmx_path.is_file(), "vendored htmx file missing"
    expected_b64 = "HGfztofotfshcF7+8n44JQL2oJmowVChPTg48S+jvZoztPfvwD79OC/LTtG6dMp+"
    expected = base64.b64decode(expected_b64 + "==")
    actual = hashlib.sha384(Path(htmx_path).read_bytes()).digest()
    assert actual == expected, "htmx.min.js SHA-384 mismatch; was the file replaced?"
