"""dashboard_sessions for SR-007 follow-up

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "dashboard_sessions",
        # UUID4 string; the cookie carries this verbatim so the auth
        # layer can look it up on every request.
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        # Best-effort source identifiers — used in the dashboard sessions
        # listing so operators can recognise their own devices. Hashed
        # rather than stored raw so the audit log + sessions table don't
        # leak per-device fingerprints if exposed.
        sa.Column("source_ip", sa.String(64), nullable=True),
        sa.Column("user_agent_hash", sa.String(64), nullable=True),
        # NULL until the operator (or a token rotation) revokes the row.
        # Auth-time lookup rejects any session with revoked_at != NULL.
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(64), nullable=True),
    )
    op.create_index(
        "idx_dashboard_sessions_revoked_at",
        "dashboard_sessions",
        ["revoked_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_dashboard_sessions_revoked_at", table_name="dashboard_sessions"
    )
    op.drop_table("dashboard_sessions")
