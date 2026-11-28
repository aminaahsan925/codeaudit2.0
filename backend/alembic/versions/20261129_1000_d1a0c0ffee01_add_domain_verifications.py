"""add domain verifications (server-issued domain tokens)

Revision ID: d1a0c0ffee01
Revises: c8d24691a570
Create Date: 2026-11-29 10:00:00

One server-issued verification token per (host, owner). Owner is the
principal subject, or null for guests.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d1a0c0ffee01"
down_revision: str | Sequence[str] | None = "c8d24691a570"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "domain_verifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("host", sa.String(length=253), nullable=False),
        sa.Column("owner", sa.String(length=255), nullable=True),
        sa.Column("token", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_domain_verifications")),
        sa.UniqueConstraint("host", "owner", name=op.f("uq_domain_verifications_host_owner")),
    )
    op.create_index(
        op.f("ix_domain_verifications_host"), "domain_verifications", ["host"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_domain_verifications_host"), table_name="domain_verifications")
    op.drop_table("domain_verifications")
