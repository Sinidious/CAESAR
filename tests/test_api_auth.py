"""Tests for the v1 bearer-token auth middleware (SR-001 follow-up)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import (
    CaesarSettings,
    DatabaseSettings,
    LLMSettings,
    LogSettings,
    ServerSettings,
)
from caesar.praetor.api_auth import (
    PROTECTED_PREFIXES,
    _path_is_protected,
    warn_if_lan_bind_without_token,
)
from tests.conftest import FakeGateway


def _settings_with_token(
    db_url: str, *, token: str | None, host: str = "127.0.0.1"
) -> CaesarSettings:
    return CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=None, model="fake-model", system_prompt="Test."),
        log=LogSettings(format="console", level="DEBUG"),
        server=ServerSettings(
            host=host,
            api_token=SecretStr(token) if token is not None else None,
        ),
    )


@pytest.fixture
async def authed_client(
    db_url: str,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
) -> AsyncIterator[AsyncClient]:
    """Praetor app with ``api_token=s3cret`` set."""

    from caesar.praetor.app import create_app

    settings = _settings_with_token(db_url, token="s3cret")
    app = create_app(settings=settings, gateway=fake_gateway, engine=engine)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# --- path matcher -----------------------------------------------------


def test_path_is_protected_matches_exact_chat() -> None:
    assert _path_is_protected("/v1/chat") is True


def test_path_is_protected_matches_chat_subpath() -> None:
    assert _path_is_protected("/v1/chat/anything") is True


def test_path_is_protected_matches_devices_list() -> None:
    assert _path_is_protected("/v1/devices") is True


def test_path_is_protected_matches_devices_entity() -> None:
    assert _path_is_protected("/v1/devices/light.kitchen") is True


def test_path_is_protected_matches_devices_services() -> None:
    assert _path_is_protected("/v1/devices/services") is True


def test_path_is_protected_misses_hook() -> None:
    """Webhook triggers have their own per-trigger bearer auth (ADR-0032)."""

    assert _path_is_protected("/v1/hook/some-trigger") is False


def test_path_is_protected_misses_dashboard() -> None:
    assert _path_is_protected("/dashboard/facts") is False


def test_path_is_protected_misses_metrics() -> None:
    assert _path_is_protected("/metrics") is False


def test_path_is_protected_misses_health() -> None:
    assert _path_is_protected("/health") is False


def test_protected_prefixes_pinned_to_chat_and_devices() -> None:
    """Lock the public contract: only /v1/chat and /v1/devices are gated."""

    assert PROTECTED_PREFIXES == ("/v1/chat", "/v1/devices")


# --- middleware: no token configured ----------------------------------


async def test_chat_open_when_no_token_configured(client: AsyncClient) -> None:
    """The default fixture has no api_token; /v1/chat stays unauthenticated."""

    r = await client.post("/v1/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200


# --- middleware: token configured -------------------------------------


async def test_chat_rejects_missing_authorization(authed_client: AsyncClient) -> None:
    r = await authed_client.post("/v1/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 401
    assert r.headers.get("WWW-Authenticate") == 'Bearer realm="caesar-v1"'
    assert "Authorization: Bearer" in r.json()["detail"]


async def test_chat_rejects_wrong_token(authed_client: AsyncClient) -> None:
    r = await authed_client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": "Bearer wrong"},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid API token."


async def test_chat_accepts_correct_token(authed_client: AsyncClient) -> None:
    r = await authed_client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": "Bearer s3cret"},
    )
    assert r.status_code == 200


async def test_chat_accepts_case_insensitive_bearer_prefix(
    authed_client: AsyncClient,
) -> None:
    """RFC 6750 says the scheme is case-insensitive."""

    r = await authed_client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": "bearer s3cret"},
    )
    assert r.status_code == 200
    r2 = await authed_client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": "BEARER s3cret"},
    )
    assert r2.status_code == 200


async def test_chat_rejects_non_bearer_scheme(authed_client: AsyncClient) -> None:
    r = await authed_client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": "Basic s3cret"},
    )
    assert r.status_code == 401


# --- middleware: scope ------------------------------------------------


async def test_devices_list_requires_token(authed_client: AsyncClient) -> None:
    """GET /v1/devices leaks the HA entity inventory; protected too."""

    r = await authed_client.get("/v1/devices")
    assert r.status_code == 401


async def test_devices_entity_requires_token(authed_client: AsyncClient) -> None:
    r = await authed_client.get("/v1/devices/light.kitchen")
    assert r.status_code == 401


async def test_hook_path_skips_token_check(authed_client: AsyncClient) -> None:
    """Webhooks have their own per-trigger bearer auth; the global token
    must not gate them or third-party callers break."""

    r = await authed_client.post("/v1/hook/nonexistent", json={})
    # Without the global-token gate, the route's own per-trigger auth
    # path runs and produces a 404 for the unknown trigger (not a 401
    # from our middleware).
    assert r.status_code != 401


async def test_health_unaffected_by_token(authed_client: AsyncClient) -> None:
    r = await authed_client.get("/healthz")
    assert r.status_code == 200


async def test_metrics_unaffected_by_v1_token(authed_client: AsyncClient) -> None:
    """/metrics has its own SR-003 auth path; the v1 token doesn't gate it."""

    r = await authed_client.get("/metrics")
    # No CAESAR_METRICS__TOKEN is set in the test settings, so /metrics
    # stays open. Confirms the v1 middleware leaves it alone.
    assert r.status_code == 200


# --- warn_if_lan_bind_without_token ----------------------------------


def test_warn_silent_on_loopback_without_token(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _settings_with_token(db_url, token=None, host="127.0.0.1")
    warn_if_lan_bind_without_token(settings)
    assert "lan_bind_without_api_token" not in capsys.readouterr().out


def test_warn_silent_on_lan_bind_with_token(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _settings_with_token(db_url, token="s3cret", host="0.0.0.0")
    warn_if_lan_bind_without_token(settings)
    assert "lan_bind_without_api_token" not in capsys.readouterr().out


def test_warn_fires_on_lan_bind_without_token(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The combination operators are most likely to misconfigure."""

    settings = _settings_with_token(db_url, token=None, host="0.0.0.0")
    warn_if_lan_bind_without_token(settings)
    out = capsys.readouterr().out
    assert "lan_bind_without_api_token" in out
    assert "SR-001" in out


def test_warn_silent_on_ipv6_loopback(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _settings_with_token(db_url, token=None, host="::1")
    warn_if_lan_bind_without_token(settings)
    assert "lan_bind_without_api_token" not in capsys.readouterr().out
