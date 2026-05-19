"""Bearer-token auth for ``/v1/chat`` and ``/v1/devices/*`` (SR-001 fu).

Mirrors the SR-003 ``/metrics`` shape: when
:attr:`caesar.config.ServerSettings.api_token` is set, listed prefixes
require ``Authorization: Bearer <token>`` and a constant-time compare;
when unset, the endpoints are open and the operator's loopback bind is
the boundary (SR-001 mitigation).

Why a middleware rather than route ``Depends``:

- "Protect a whole prefix" is the natural shape — a new route under
  ``/v1/chat/...`` would otherwise have to *remember* to add a dep.
- The path-prefix matcher is trivial (``startswith``); no measurable
  overhead vs an unauthenticated request.
- Pairs cleanly with the existing ``request_id_middleware`` and
  ``dashboard_security_headers_middleware``.

``/v1/hook/*`` is intentionally excluded — webhook triggers carry
their own per-trigger bearer tokens (ADR-0032 §4), and a global token
on top would force third-party callers (HA automations, Zapier) to
know both. ``/dashboard/*`` and ``/metrics`` have their own auth
paths and are also skipped.
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from caesar.config import CaesarSettings
from caesar.log import get_logger

logger = get_logger("caesar.praetor.api_auth")

_BEARER = "bearer "  # case-insensitive prefix per RFC 6750
_WWW_AUTHENTICATE = 'Bearer realm="caesar-v1"'

# Paths whose access is gated by ``ServerSettings.api_token``. Anything
# not matching one of these prefixes flows through unchanged.
PROTECTED_PREFIXES: tuple[str, ...] = ("/v1/chat", "/v1/devices")


def _path_is_protected(path: str) -> bool:
    """True iff the request path falls under one of the gated prefixes."""

    return any(path == p or path.startswith(p + "/") for p in PROTECTED_PREFIXES)


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": detail},
        headers={"WWW-Authenticate": _WWW_AUTHENTICATE},
    )


def api_token_middleware(
    settings: CaesarSettings,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    """Build the ASGI middleware closed over the resolved settings.

    Returned as a closure so the token is looked up once at app
    construction time and not on every request. Test fakes pass their
    own settings instance.
    """

    async def middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if settings.server.api_token is None:
            return await call_next(request)
        if not _path_is_protected(request.url.path):
            return await call_next(request)

        header = request.headers.get("Authorization", "")
        if not header.lower().startswith(_BEARER):
            return _unauthorized("Authorization: Bearer <token> required.")

        presented = header[len(_BEARER) :].strip()
        expected = settings.server.api_token.get_secret_value()
        if not secrets.compare_digest(presented, expected):
            return _unauthorized("Invalid API token.")

        return await call_next(request)

    return middleware


def warn_if_lan_bind_without_token(settings: CaesarSettings) -> None:
    """Emit a structured warn log when the operator binds to a
    non-loopback host without setting an API token.

    Called from the lifespan at startup so the gap is impossible to
    miss in a typical operator setup. The warning fires once and is
    purely informational — operators who deliberately want unauthed
    LAN access can ignore it.
    """

    host = settings.server.host
    loopback = host in {"127.0.0.1", "::1", "localhost"}
    if not loopback and settings.server.api_token is None:
        logger.warning(
            "praetor.lan_bind_without_api_token",
            host=host,
            message=(
                "CAESAR_SERVER__HOST is non-loopback but "
                "CAESAR_SERVER__API_TOKEN is unset. "
                "/v1/chat and /v1/devices are reachable from the LAN "
                "without authentication. See SECURITY-REVIEW.md SR-001."
            ),
        )
