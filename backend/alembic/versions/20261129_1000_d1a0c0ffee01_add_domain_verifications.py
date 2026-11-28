"""add domain verifications (server-issued domain tokens)

Revision ID: d1a0c0ffee01
Revises: c8d24691a570
Create Date: 2026-11-29 10:00:00

Stub created by the release lead; the access-control work fills it in.
"""

from collections.abc import Sequence

revision: str = "d1a0c0ffee01"
down_revision: str | Sequence[str] | None = "c8d24691a570"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
