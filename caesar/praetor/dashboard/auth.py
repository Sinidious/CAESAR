"""Single-token cookie auth for the dashboard (ADR-0021, SR-007 fu).

The operator sets ``CAESAR_DASHBOARD__TOKEN``. The login form accepts
a matching token, creates a per-cookie session row in
``dashboard_sessions`` (SR-007 fu), and sets a signed cookie carrying
that session id.

The signature uses ``itsdangerous`` with a key that is either:

- ``CAESAR_DASHBOARD__SIGNING_KEY`` when the operator set one
  explicitly. The cookie HMAC is then independent of the auth token;
  rotating the auth token alone does NOT log existing sessions out
  (the operator must rotate the signing key separately to do that).
- Derived from the auth token via HMAC-SHA256 with a fixed salt when
  the operator did not set a signing key. This preserves the legacy
  "rotate the token, log everyone out" behaviour while still keeping
  the on-disk signing material one step removed from the bearer
  secret (SR-006).

The cookie payload (after SR-007 fu) is the per-session UUID. Server
side, the auth dependency looks the UUID up in ``dashboard_sessions``
and rejects revoked or unknown rows. That's how
``/dashboard/sessions`` revoke buttons work — flip the row server
side, every subsequent request 401s even if the cookie's signature
still verifies.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import HTTPException, Request, status
from itsdangerous import BadSignature, URLSafeSerializer

from caesar.config import DashboardSettings

_KDF_SALT = b"caesar.dashboard.signing.v1"


def derive_signing_key(settings: DashboardSettings) -> str:
    """Return the cookie signing key for the configured dashboard.

    Raises ``ValueError`` if neither a token nor a signing key is set
    — the dashboard router only mounts when ``token`` is non-None, so
    this is a guardrail.
    """

    if settings.signing_key is not None:
        return settings.signing_key.get_secret_value()
    if settings.token is None:
        raise ValueError("Cannot derive dashboard signing key: token is unset.")
    token_bytes = settings.token.get_secret_value().encode("utf-8")
    return hmac.new(_KDF_SALT, token_bytes, hashlib.sha256).hexdigest()


def _serializer(signing_key: str) -> URLSafeSerializer:
    return URLSafeSerializer(signing_key, salt="caesar.dashboard")


def make_session_cookie(signing_key: str, session_id: str = "ok") -> str:
    """Return the signed cookie value for a valid login.

    Defaults the payload to the legacy ``"ok"`` sentinel so v1.x tests
    that don't care about the per-session table keep compiling — but
    the production login flow (in routes.py) always passes a real
    session UUID after SR-007 fu.
    """

    return _serializer(signing_key).dumps(session_id)


def read_session_cookie(signing_key: str, raw_cookie: str) -> str | None:
    """Return the cookie's signed payload, or ``None`` on bad signature."""

    try:
        loaded = _serializer(signing_key).loads(raw_cookie)
    except BadSignature:
        return None
    if isinstance(loaded, str):
        return loaded
    return None


def verify_session_cookie(signing_key: str, raw_cookie: str) -> bool:
    """Back-compat: returns True iff the signature verifies.

    SR-007 fu callers should use :func:`read_session_cookie` to get
    the session id; this remains so existing call sites keep working
    until they're migrated.
    """

    return read_session_cookie(signing_key, raw_cookie) is not None


async def require_session(request: Request) -> str:
    """FastAPI dependency: 401 unless the cookie verifies AND points at
    a live (non-revoked) session row. Returns the session id so route
    handlers can pass it to ``revoke_all_except`` etc.

    The store lookup is the SR-007 follow-up: a revoked session row
    causes the next request to 401 even if the cookie signature is
    still valid. That's the "log out everywhere" hook.
    """

    settings: DashboardSettings = request.app.state.settings.dashboard
    if settings.token is None:  # pragma: no cover - router not mounted if so
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    raw = request.cookies.get(settings.cookie_name)
    if raw is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    session_id = read_session_cookie(derive_signing_key(settings), raw)
    if session_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    # Legacy cookies (the literal "ok" string from the pre-SR-007-fu
    # flow) survived signature verification but don't point at a real
    # session row. Reject so operators have to log back in once, which
    # also gives them a row in the new sessions table.
    store = getattr(request.app.state, "session_store", None)
    if store is None:  # pragma: no cover - lifespan always wires it
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    session = await store.get(session_id)
    if session is None or session.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    await store.touch(session_id)
    return session_id


def token_matches(provided: str, settings: DashboardSettings) -> bool:
    """Constant-time compare against the configured token."""

    expected = settings.token.get_secret_value() if settings.token else ""
    return bool(expected) and secrets.compare_digest(provided, expected)
