"""add run heartbeat, coverage and skip reasons

Revision ID: d2b0c0ffee02
Revises: d1a0c0ffee01
Create Date: 2026-11-29 10:01:00

Stub created by the release lead; the run-pipeline work fills it in.
"""

from collections.abc import Sequence

revision: str = "d2b0c0ffee02"
down_revision: str | Sequence[str] | None = "d1a0c0ffee01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
