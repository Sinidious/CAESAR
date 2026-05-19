"""Schema declarations (SQLAlchemy Core).

The audit log table is intentionally documented as the public shape —
the dashboard reads from it, replay reads from it, and operators read
from it. Per ADR-0012 the row is the API.
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
)
from sqlalchemy import Column as C

metadata = MetaData()

audit_log = Table(
    "audit_log",
    metadata,
    C("id", Integer, primary_key=True, autoincrement=True),
    C("ts", DateTime(timezone=True), nullable=False, index=True),
    C("event_type", String(64), nullable=False, index=True),
    C("payload", JSON, nullable=False),
)
"""Append-only record of every brain decision (ADR-0012)."""


app_settings = Table(
    "app_settings",
    metadata,
    C("key", String(64), primary_key=True),
    C("value", String, nullable=False),
    C("updated_at", DateTime(timezone=True), nullable=False),
)
"""Operator-tunable runtime settings.

A flat key/value store. v0.5 writes ``llm.system_prompt`` here from
the dashboard so operators can adjust CAESAR's voice without an env
var + restart. The env-loaded ``CaesarSettings`` is still the default
when no row is present.
"""


semantic_chunks = Table(
    "semantic_chunks",
    metadata,
    C("id", Integer, primary_key=True, autoincrement=True),
    C("audit_log_id", Integer, nullable=False, unique=True, index=True),
    C("text", String, nullable=False),
    C("embedding", JSON, nullable=False),
    C("model", String(64), nullable=False),
    C("created_at", DateTime(timezone=True), nullable=False),
)
"""Embedded slices of episodic memory (ADR-0010 amendment).

One row per indexed ``audit_log`` row; ``audit_log_id`` is unique so
the indexer can re-run idempotently. Embedding is stored as a JSON
array of floats; v0.4 ranks candidates with Python-side cosine. A
later milestone will swap the search path to a vector-index extension
without changing this schema.
"""


personal_facts = Table(
    "personal_facts",
    metadata,
    C("id", Integer, primary_key=True, autoincrement=True),
    C("key", String(128), nullable=False, unique=True, index=True),
    C("value", String, nullable=False),
    C("confidence", Float, nullable=False, default=1.0),
    C("first_seen_at", DateTime(timezone=True), nullable=False),
    C("last_confirmed_at", DateTime(timezone=True), nullable=False, index=True),
    C("source_audit_id", Integer, nullable=True),
)
"""Operator-visible personal facts CAESAR has extracted (ADR-0033, v1.8).

One row per distinct fact, keyed by a dot-namespaced identifier
(``dog.name``, ``preference.coffee``, ``address.city``).
``UNIQUE(key)`` means facts update in place: when the operator says
"actually his name is Bowser", the row's ``value`` overwrites and
``last_confirmed_at`` advances; the prior value lands in audit_log
as a ``memory.fact.updated`` row so the change history is replayable.
"""


memory_extract_cursor = Table(
    "memory_extract_cursor",
    metadata,
    C("id", Integer, primary_key=True),
    C("last_audit_id", Integer, nullable=False, default=0),
    C("updated_at", DateTime(timezone=True), nullable=False),
)
"""Cursor row for the v1.8 ``memory.extract`` worker (ADR-0033).

Singleton row (``id=1``). Tracks the highest ``audit_log.id`` the
extractor has already processed so a restart resumes where it left
off without reprocessing every historical chat.
"""


episode_summaries = Table(
    "episode_summaries",
    metadata,
    C("id", Integer, primary_key=True, autoincrement=True),
    C("audit_log_id", Integer, nullable=False, unique=True, index=True),
    C("summary", String, nullable=False),
    C("embedding", JSON, nullable=False),
    C("model", String(64), nullable=False),
    C("created_at", DateTime(timezone=True), nullable=False, index=True),
    C("last_recalled_at", DateTime(timezone=True), nullable=True),
    C("recall_count", Integer, nullable=False, default=0),
)
"""Per-chat episode summaries with embeddings (ADR-0034, v1.9).

One row per ``chat.completed`` audit row that the summariser has
processed. ``UNIQUE(audit_log_id)`` means re-runs are idempotent
(same row → same id, summary replaces in place). ``recall_count``
and ``last_recalled_at`` feed the importance score so episodes
recently surfaced rank higher in subsequent recalls.
"""


memory_summarise_cursor = Table(
    "memory_summarise_cursor",
    metadata,
    C("id", Integer, primary_key=True),
    C("last_audit_id", Integer, nullable=False, default=0),
    C("updated_at", DateTime(timezone=True), nullable=False),
)
"""Cursor row for the v1.9 ``memory.summarise`` worker (ADR-0034).

Singleton row (``id=1``). Tracks the highest ``audit_log.id`` the
summariser has already processed. Same shape as
``memory_extract_cursor``; v1.8 and v1.9 advance independently.
"""


dashboard_sessions = Table(
    "dashboard_sessions",
    metadata,
    C("id", String(36), primary_key=True),
    C("created_at", DateTime(timezone=True), nullable=False),
    C("last_seen_at", DateTime(timezone=True), nullable=False),
    C("source_ip", String(64), nullable=True),
    C("user_agent_hash", String(64), nullable=True),
    C("revoked_at", DateTime(timezone=True), nullable=True, index=True),
    C("revoked_reason", String(64), nullable=True),
)
"""Per-cookie session records (SR-007 follow-up).

The dashboard cookie carries a UUID that points at one row here; the
auth dependency looks up the row on every request and rejects if
``revoked_at`` is non-null. Operators can revoke individual rows
("log this kitchen tablet out") or every row at once ("log out
everywhere") via ``/dashboard/sessions``. Closes the residual on
SR-007.
"""
