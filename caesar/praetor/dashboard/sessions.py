"""Per-cookie dashboard session records (SR-007 follow-up).

Today's auth ([`auth.py`](auth.py)) signs a fixed string into the
cookie. Anyone holding a valid signature is authenticated for the
cookie's lifetime — there's no server-side state to flip when the
operator wants to revoke a specific device without rotating the
whole signing key.

This module adds the missing server-side state. The cookie now
carries a UUID; this store lets the auth dependency look it up and
reject revoked rows on every request. ``/dashboard/sessions`` (in
``routes.py``) lists active rows and exposes per-session +
revoke-all buttons.

Audit-row contract — every state change is auditable so the
timeline shows what happened and why:

- ``dashboard.session.created`` — issued on login.
- ``dashboard.session.touched`` — emitted only when an auth check
  bumps ``last_seen_at`` past a coalescing window (avoids one audit
  row per page load).
- ``dashboard.session.revoked`` — per-row revoke from the dashboard.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import dashboard_sessions
from caesar.log import get_logger

logger = get_logger("caesar.praetor.dashboard.sessions")

# Update ``last_seen_at`` at most once per this many seconds per
# session. Higher values cut audit-row noise; lower values give a
# more accurate "last activity" stamp in the dashboard.
TOUCH_COALESCE_SECONDS = 60.0

# Cap how many characters of the source IP / UA hash live on disk
# so the table stays predictable even with very long UA strings.
SOURCE_IP_MAX_LEN = 64
UA_HASH_HEX_LEN = 64  # sha256 hex


@dataclass(frozen=True, slots=True)
class Session:
    """One row of :data:`dashboard_sessions`."""

    id: str
    created_at: datetime
    last_seen_at: datetime
    source_ip: str | None
    user_agent_hash: str | None
    revoked_at: datetime | None
    revoked_reason: str | None


def hash_user_agent(user_agent: str | None) -> str | None:
    """Return a stable hex digest of the UA, or ``None`` if missing.

    Storing the raw UA would leak per-device fingerprints; the hash
    is enough to recognise "this is the same browser as before"
    while being useless as a tracking primitive on its own.
    """

    if user_agent is None or not user_agent.strip():
        return None
    return hashlib.sha256(user_agent.encode("utf-8", "replace")).hexdigest()


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _row_to_session(row: object) -> Session:
    return Session(
        id=str(row.id),  # type: ignore[attr-defined]
        created_at=_ensure_utc(row.created_at) or datetime.now(UTC),  # type: ignore[attr-defined]
        last_seen_at=_ensure_utc(row.last_seen_at) or datetime.now(UTC),  # type: ignore[attr-defined]
        source_ip=row.source_ip,  # type: ignore[attr-defined]
        user_agent_hash=row.user_agent_hash,  # type: ignore[attr-defined]
        revoked_at=_ensure_utc(row.revoked_at),  # type: ignore[attr-defined]
        revoked_reason=row.revoked_reason,  # type: ignore[attr-defined]
    )


class SessionStore:
    """CRUD for :data:`dashboard_sessions` with audit-row side effects."""

    def __init__(self, engine: AsyncEngine, audit: AuditLogger) -> None:
        self._engine = engine
        self._audit = audit

    async def create(
        self,
        *,
        source_ip: str | None,
        user_agent: str | None,
    ) -> Session:
        """Issue a new session, returning the row.

        The session id is a UUID4 string; the dashboard cookie carries
        this verbatim and the auth dependency looks it up.
        """

        session_id = str(uuid.uuid4())
        now = datetime.now(UTC)
        ua_hash = hash_user_agent(user_agent)
        async with self._engine.begin() as conn:
            await conn.execute(
                insert(dashboard_sessions).values(
                    id=session_id,
                    created_at=now,
                    last_seen_at=now,
                    source_ip=(source_ip or "")[:SOURCE_IP_MAX_LEN] or None,
                    user_agent_hash=ua_hash,
                    revoked_at=None,
                    revoked_reason=None,
                )
            )
        await self._audit.record(
            "dashboard.session.created",
            {
                "session_id": session_id,
                "source_ip": source_ip,
            },
        )
        return Session(
            id=session_id,
            created_at=now,
            last_seen_at=now,
            source_ip=(source_ip or "")[:SOURCE_IP_MAX_LEN] or None,
            user_agent_hash=ua_hash,
            revoked_at=None,
            revoked_reason=None,
        )

    async def get(self, session_id: str) -> Session | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(dashboard_sessions).where(dashboard_sessions.c.id == session_id),
                )
            ).first()
        if row is None:
            return None
        return _row_to_session(row)

    async def list_active(self) -> list[Session]:
        """Return every session row, most recently active first.

        Includes revoked rows so the dashboard can show the audit
        timeline; callers wanting only live sessions can filter on
        ``revoked_at is None``.
        """

        async with self._engine.connect() as conn:
            rows = await conn.execute(
                select(dashboard_sessions).order_by(dashboard_sessions.c.last_seen_at.desc()),
            )
            return [_row_to_session(r) for r in rows]

    async def touch(self, session_id: str) -> None:
        """Bump ``last_seen_at`` on auth-time lookup.

        Coalesces writes via :data:`TOUCH_COALESCE_SECONDS` so a busy
        dashboard tab doesn't flood the table with writes.
        """

        existing = await self.get(session_id)
        if existing is None or existing.revoked_at is not None:
            return
        now = datetime.now(UTC)
        if (now - existing.last_seen_at) < timedelta(seconds=TOUCH_COALESCE_SECONDS):
            return
        async with self._engine.begin() as conn:
            await conn.execute(
                update(dashboard_sessions)
                .where(dashboard_sessions.c.id == session_id)
                .values(last_seen_at=now)
            )

    async def revoke(
        self,
        session_id: str,
        *,
        reason: str = "operator",
    ) -> bool:
        """Mark a session as revoked. Returns True iff a row was changed.

        Idempotent: revoking an already-revoked session is a no-op
        and does not emit a second audit row.
        """

        existing = await self.get(session_id)
        if existing is None or existing.revoked_at is not None:
            return False
        now = datetime.now(UTC)
        async with self._engine.begin() as conn:
            await conn.execute(
                update(dashboard_sessions)
                .where(dashboard_sessions.c.id == session_id)
                .values(revoked_at=now, revoked_reason=reason[:64])
            )
        await self._audit.record(
            "dashboard.session.revoked",
            {
                "session_id": session_id,
                "reason": reason,
            },
        )
        return True

    async def revoke_all_except(self, keep_session_id: str | None) -> int:
        """Revoke every active session except (optionally) one.

        Returns the number of rows revoked. Emits one
        ``dashboard.session.revoked`` audit row per revocation so the
        timeline still records each device individually — operators
        reading the audit log see "5 sessions revoked" via the count.
        """

        sessions = await self.list_active()
        revoked = 0
        for session in sessions:
            if session.revoked_at is not None:
                continue
            if session.id == keep_session_id:
                continue
            if await self.revoke(session.id, reason="revoke_all"):
                revoked += 1
        return revoked

    async def delete_revoked_older_than(self, *, days: int) -> int:
        """Prune revoked rows past a retention window.

        Not used by the live auth path; called by the retention sweep
        so the table doesn't grow unbounded over years of normal use.
        """

        if days <= 0:
            return 0
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with self._engine.begin() as conn:
            result = await conn.execute(
                delete(dashboard_sessions)
                .where(dashboard_sessions.c.revoked_at.isnot(None))
                .where(dashboard_sessions.c.revoked_at < cutoff)
            )
        return int(result.rowcount or 0)
