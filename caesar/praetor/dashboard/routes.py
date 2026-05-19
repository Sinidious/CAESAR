"""Dashboard routes (ADR-0021).

All routes live under ``/dashboard``. The router is built only when
``CAESAR_DASHBOARD__TOKEN`` is configured (see ``caesar.praetor.app``);
when absent, the routes don't exist at all.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import CaesarSettings, DashboardSettings
from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log
from caesar.db.settings_store import SettingsStore
from caesar.legion.registry import WorkerRegistry
from caesar.log import get_logger
from caesar.memory.facts import FactsStore
from caesar.praetor.audit_bus import AuditEventBus
from caesar.praetor.dashboard.auth import (
    derive_signing_key,
    make_session_cookie,
    require_session,
    token_matches,
)
from caesar.praetor.dashboard.rate_limit import LoginRateLimiter
from caesar.praetor.dashboard.sessions import SessionStore
from caesar.praetor.dashboard.views import load_agent_activity, load_intents

PACKAGE_ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_ROOT / "templates"
STATIC_DIR = PACKAGE_ROOT / "static"

logger = get_logger("caesar.praetor.dashboard")


def _settings_from(request: Request) -> DashboardSettings:
    return cast(DashboardSettings, request.app.state.settings.dashboard)


def _engine_from(request: Request) -> AsyncEngine:
    return cast(AsyncEngine, request.app.state.engine)


def _bus_from(request: Request) -> AuditEventBus:
    return cast(AuditEventBus, request.app.state.audit_bus)


def _registry_from(request: Request) -> WorkerRegistry | None:
    return cast("WorkerRegistry | None", request.app.state.registry)


def _settings_store_from(request: Request) -> SettingsStore:
    return cast(SettingsStore, request.app.state.settings_store)


def _audit_from(request: Request) -> AuditLogger:
    return cast(AuditLogger, request.app.state.audit)


def _caesar_settings_from(request: Request) -> CaesarSettings:
    return cast(CaesarSettings, request.app.state.settings)


def _login_rate_limiter_from(request: Request) -> LoginRateLimiter:
    return cast(LoginRateLimiter, request.app.state.login_rate_limiter)


def _facts_store_from(request: Request) -> FactsStore:
    """v1.8 (ADR-0033): facts_store is always attached by the lifespan."""

    return cast(FactsStore, request.app.state.facts_store)


def _client_key(request: Request) -> str:
    """Identifier for rate-limit bucketing. Source IP, or 'unknown'."""

    return request.client.host if request.client else "unknown"


SettingsDep = Annotated[DashboardSettings, Depends(_settings_from)]
EngineDep = Annotated[AsyncEngine, Depends(_engine_from)]
BusDep = Annotated[AuditEventBus, Depends(_bus_from)]
RegistryDep = Annotated["WorkerRegistry | None", Depends(_registry_from)]
SettingsStoreDep = Annotated[SettingsStore, Depends(_settings_store_from)]
AuditDep = Annotated[AuditLogger, Depends(_audit_from)]
CaesarSettingsDep = Annotated[CaesarSettings, Depends(_caesar_settings_from)]
LoginRateLimiterDep = Annotated[LoginRateLimiter, Depends(_login_rate_limiter_from)]
FactsStoreDep = Annotated[FactsStore, Depends(_facts_store_from)]
SessionDep = Annotated[str, Depends(require_session)]


def _session_store_from(request: Request) -> SessionStore:
    return cast("SessionStore", request.app.state.session_store)


SessionStoreDep = Annotated["SessionStore", Depends(_session_store_from)]


def build_router() -> APIRouter:
    """Construct the dashboard router. Mounts no static files itself."""

    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    router = APIRouter(prefix="/dashboard", tags=["dashboard"])

    @router.get("/login", response_class=HTMLResponse)
    async def get_login(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "login.html", {"error": None})

    @router.post("/login", response_model=None)
    async def post_login(
        request: Request,
        token: Annotated[str, Form()],
        settings: SettingsDep,
        limiter: LoginRateLimiterDep,
        session_store: SessionStoreDep,
    ) -> HTMLResponse | RedirectResponse:
        client = _client_key(request)
        if not limiter.check(client):
            retry_after = int(limiter.retry_after_seconds(client)) + 1
            return templates.TemplateResponse(
                request,
                "login.html",
                {"error": f"Too many failed attempts. Try again in {retry_after}s."},
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(retry_after)},
            )
        if not token_matches(token, settings):
            limiter.record_failure(client)
            return templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Invalid token."},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        assert settings.token is not None
        # SR-007 fu: a successful login creates a server-side session
        # row and bakes its id into the cookie. The auth dependency
        # looks the row up on every request and rejects if it's been
        # revoked from /dashboard/sessions.
        session = await session_store.create(
            source_ip=_client_key(request),
            user_agent=request.headers.get("User-Agent"),
        )
        cookie = make_session_cookie(derive_signing_key(settings), session.id)
        response = RedirectResponse(url="/dashboard", status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(
            settings.cookie_name,
            cookie,
            max_age=settings.cookie_max_age_seconds,
            httponly=True,
            samesite="lax",
        )
        return response

    @router.post("/logout")
    async def post_logout(
        request: Request,
        settings: SettingsDep,
        session_store: SessionStoreDep,
    ) -> RedirectResponse:
        # Revoke the row server-side so the cookie is dead even if it
        # leaked somewhere (e.g. shared device) before the operator
        # logged out.
        raw = request.cookies.get(settings.cookie_name)
        if raw is not None:
            from caesar.praetor.dashboard.auth import read_session_cookie

            session_id = read_session_cookie(derive_signing_key(settings), raw)
            if session_id is not None:
                await session_store.revoke(session_id, reason="logout")
        response = RedirectResponse(url="/dashboard/login", status_code=status.HTTP_303_SEE_OTHER)
        response.delete_cookie(settings.cookie_name)
        return response

    @router.get("", response_class=HTMLResponse)
    async def home(request: Request, _: SessionDep) -> HTMLResponse:
        return templates.TemplateResponse(request, "home.html", {})

    @router.get("/audit", response_class=HTMLResponse)
    async def audit_rows(
        request: Request,
        _: SessionDep,
        settings: SettingsDep,
        engine: EngineDep,
    ) -> HTMLResponse:
        stmt = select(audit_log).order_by(desc(audit_log.c.id)).limit(settings.history_limit)
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().all()
        items = [
            {
                "id": int(row["id"]),
                "ts": row["ts"].isoformat() if row["ts"] is not None else "",
                "event_type": row["event_type"],
                "payload": json.dumps(row["payload"] or {}, default=str)[:200],
            }
            for row in rows
        ]
        return templates.TemplateResponse(request, "_audit_rows.html", {"items": items})

    @router.get("/intents", response_class=HTMLResponse)
    async def intents(
        request: Request,
        _: SessionDep,
        settings: SettingsDep,
        engine: EngineDep,
    ) -> HTMLResponse:
        intents = await load_intents(engine, limit=settings.history_limit)
        return templates.TemplateResponse(request, "intents.html", {"intents": intents})

    @router.get("/agents", response_class=HTMLResponse)
    async def agents(
        request: Request,
        _: SessionDep,
        settings: SettingsDep,
        engine: EngineDep,
        registry: RegistryDep,
    ) -> HTMLResponse:
        workers = registry.workers if registry is not None else {}
        agent_rows, dispatches = await load_agent_activity(
            engine, workers=workers, history_limit=settings.history_limit
        )
        return templates.TemplateResponse(
            request,
            "agents.html",
            {
                "agents": agent_rows,
                "dispatches": dispatches,
                "bus_enabled": registry is not None,
            },
        )

    @router.get("/settings", response_class=HTMLResponse)
    async def get_settings_page(
        request: Request,
        _: SessionDep,
        store: SettingsStoreDep,
        caesar_settings: CaesarSettingsDep,
    ) -> HTMLResponse:
        current = await store.get_system_prompt()
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "system_prompt": current
                if current is not None
                else caesar_settings.llm.system_prompt,
                "is_overridden": current is not None,
                "default_prompt": caesar_settings.llm.system_prompt,
                "saved": False,
            },
        )

    @router.post("/settings", response_model=None)
    async def post_settings(
        request: Request,
        _: SessionDep,
        store: SettingsStoreDep,
        audit: AuditDep,
        caesar_settings: CaesarSettingsDep,
        system_prompt: Annotated[str, Form()],
    ) -> HTMLResponse:
        prompt = system_prompt.strip()
        if prompt:
            await store.set_system_prompt(prompt)
            await audit.record(
                "settings.updated",
                {"key": "llm.system_prompt", "length": len(prompt)},
            )
            # SR-012: surface the override in operator process logs as
            # well as the audit log. An attacker who reaches the
            # settings page (post-SR-002) shouldn't be able to rewrite
            # the brain's persona silently.
            logger.warning(
                "dashboard.system_prompt_override_set",
                source_ip=_client_key(request),
                length=len(prompt),
            )
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "system_prompt": prompt or caesar_settings.llm.system_prompt,
                "is_overridden": bool(prompt),
                "default_prompt": caesar_settings.llm.system_prompt,
                "saved": True,
            },
        )

    @router.get("/facts", response_class=HTMLResponse)
    async def facts_page(
        request: Request,
        _: SessionDep,
        store: FactsStoreDep,
    ) -> HTMLResponse:
        """List every personal fact CAESAR has remembered.

        v1.8 (ADR-0033 §5). Operator can edit / delete each row;
        edits route by id so dot-namespaced keys don't need URL
        encoding.
        """

        ranked_facts = await store.list_ranked()
        return templates.TemplateResponse(
            request,
            "facts.html",
            {"ranked_facts": ranked_facts, "saved_key": None},
        )

    @router.post("/facts/{fact_id}/edit", response_model=None)
    async def facts_edit(
        request: Request,
        _: SessionDep,
        store: FactsStoreDep,
        fact_id: int,
        value: Annotated[str, Form()],
        confidence: Annotated[float, Form()] = 1.0,
    ) -> RedirectResponse:
        existing = await store.get_by_id(fact_id)
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="fact not found")
        cleaned = value.strip()
        if not cleaned:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="value must be non-empty")
        clamped_confidence = max(0.0, min(1.0, confidence))
        await store.user_edit(key=existing.key, value=cleaned, confidence=clamped_confidence)
        logger.info(
            "dashboard.facts.edited",
            fact_id=fact_id,
            key=existing.key,
            source_ip=_client_key(request),
        )
        return RedirectResponse(url="/dashboard/facts", status_code=status.HTTP_303_SEE_OTHER)

    @router.post("/facts/{fact_id}/delete", response_model=None)
    async def facts_delete(
        request: Request,
        _: SessionDep,
        store: FactsStoreDep,
        fact_id: int,
    ) -> RedirectResponse:
        existing = await store.get_by_id(fact_id)
        if existing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="fact not found")
        await store.user_delete(existing.key)
        logger.info(
            "dashboard.facts.deleted",
            fact_id=fact_id,
            key=existing.key,
            source_ip=_client_key(request),
        )
        return RedirectResponse(url="/dashboard/facts", status_code=status.HTTP_303_SEE_OTHER)

    # --- SR-007 fu: dashboard sessions page + revoke endpoints ----------

    @router.get("/sessions", response_class=HTMLResponse)
    async def sessions_page(
        request: Request,
        session_id: SessionDep,
        session_store: SessionStoreDep,
    ) -> HTMLResponse:
        """List every dashboard session (live + revoked) with revoke buttons."""

        sessions = await session_store.list_active()
        return templates.TemplateResponse(
            request,
            "sessions.html",
            {
                "sessions": sessions,
                "current_session_id": session_id,
            },
        )

    @router.post("/sessions/{target_session_id}/revoke", response_model=None)
    async def sessions_revoke(
        request: Request,
        session_id: SessionDep,
        session_store: SessionStoreDep,
        target_session_id: str,
    ) -> RedirectResponse:
        """Revoke one session by id. If the operator revokes their own
        session, the next request 401s naturally — the redirect lands
        on the login page."""

        await session_store.revoke(target_session_id, reason="operator")
        logger.info(
            "dashboard.session.revoked.operator",
            session_id=target_session_id,
            actor_session_id=session_id,
            source_ip=_client_key(request),
        )
        return RedirectResponse(url="/dashboard/sessions", status_code=status.HTTP_303_SEE_OTHER)

    @router.post("/sessions/revoke-all", response_model=None)
    async def sessions_revoke_all(
        request: Request,
        session_id: SessionDep,
        session_store: SessionStoreDep,
    ) -> RedirectResponse:
        """Revoke every session except the one making this request.

        Operators reading "log out everywhere" should think of this as
        "log every other device out and keep this browser logged in."
        """

        revoked = await session_store.revoke_all_except(session_id)
        logger.info(
            "dashboard.session.revoked.bulk",
            count=revoked,
            actor_session_id=session_id,
            source_ip=_client_key(request),
        )
        return RedirectResponse(url="/dashboard/sessions", status_code=status.HTTP_303_SEE_OTHER)

    @router.get("/audit/stream")
    async def audit_stream(_: SessionDep, bus: BusDep) -> StreamingResponse:
        # The generator body itself can't be exercised through httpx's
        # ASGITransport (it buffers the entire response before returning),
        # so the streaming is verified by AuditEventBus unit tests + the
        # auth check on this route. End-to-end SSE is manually tested
        # with a real uvicorn process.
        async def _generate() -> AsyncIterator[bytes]:  # pragma: no cover
            async for event in bus.subscribe():
                payload = json.dumps(event, default=str)
                yield f"event: audit\ndata: {payload}\n\n".encode()

        return StreamingResponse(_generate(), media_type="text/event-stream")

    return router


def static_dir_or_404() -> Path:
    """Return the static directory; 404 if it doesn't exist."""

    if not STATIC_DIR.is_dir():  # pragma: no cover - directory always exists
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return STATIC_DIR
