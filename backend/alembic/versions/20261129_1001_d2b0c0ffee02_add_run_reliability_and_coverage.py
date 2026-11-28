"""add run heartbeat, coverage and skip reasons

Revision ID: d2b0c0ffee02
Revises: d1a0c0ffee01
Create Date: 2026-11-29 10:01:00

Adds `heartbeat_at` (stale-run detection) and the coverage columns
(`code_checked`, `live_checked`, `live_skipped_reason`, `journey_ran`,
`journey_skipped_reason`) to `audit_runs`. Booleans get a server default of
false so existing rows stay valid on SQLite and Postgres. Existing
succeeded runs are backfilled: code was checked, and the live site was
checked when a live URL was given and the domain was verified. Skip
reasons stay null for old rows (unknown), so old reports show no coverage
notes.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d2b0c0ffee02"
down_revision: str | Sequence[str] | None = "d1a0c0ffee01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_COLUMNS = (
    "journey_skipped_reason",
    "journey_ran",
    "live_skipped_reason",
    "live_checked",
    "code_checked",
    "heartbeat_at",
)


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("audit_runs") as batch_op:
        batch_op.add_column(sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column("code_checked", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("live_checked", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column("live_skipped_reason", sa.String(length=40), nullable=True))
        batch_op.add_column(
            sa.Column("journey_ran", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("journey_skipped_reason", sa.String(length=40), nullable=True)
        )

    runs = sa.table(
        "audit_runs",
        sa.column("status", sa.String()),
        sa.column("live_url", sa.Text()),
        sa.column("domain_verified", sa.Boolean()),
        sa.column("code_checked", sa.Boolean()),
        sa.column("live_checked", sa.Boolean()),
    )
    op.execute(runs.update().where(runs.c.status == "succeeded").values(code_checked=sa.true()))
    op.execute(
        runs.update()
        .where(
            runs.c.status == "succeeded",
            runs.c.live_url.is_not(None),
            runs.c.domain_verified == sa.true(),
        )
        .values(live_checked=sa.true())
    )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("audit_runs") as batch_op:
        for name in NEW_COLUMNS:
            batch_op.drop_column(name)
