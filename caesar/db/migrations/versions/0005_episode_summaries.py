"""episode_summaries + memory_summarise_cursor for v1.9 (ADR-0034)

Revision ID: 0005
Revises: 0004
Create Date: 2026-05-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "episode_summaries",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "audit_log_id",
            sa.Integer,
            nullable=False,
            unique=True,
        ),
        sa.Column("summary", sa.String, nullable=False),
        sa.Column("embedding", sa.JSON, nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_recalled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "recall_count",
            sa.Integer,
            nullable=False,
            server_default="0",
        ),
    )
    op.create_index(
        "idx_episode_summaries_audit",
        "episode_summaries",
        ["audit_log_id"],
        unique=True,
    )
    op.create_index(
        "idx_episode_summaries_created",
        "episode_summaries",
        ["created_at"],
    )

    op.create_table(
        "memory_summarise_cursor",
        # Singleton; id=1 always.
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "last_audit_id",
            sa.Integer,
            nullable=False,
            server_default="0",
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("memory_summarise_cursor")
    op.drop_index("idx_episode_summaries_created", table_name="episode_summaries")
    op.drop_index("idx_episode_summaries_audit", table_name="episode_summaries")
    op.drop_table("episode_summaries")
