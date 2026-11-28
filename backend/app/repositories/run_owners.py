"""Read-only owner lookup for audit runs.

`AuditRun` (the API schema) deliberately has no owner field, so the
access checks in the run and report routers read the owner here. Kept
separate from `AuditRunRepository` only to avoid editing it in parallel
with other work; it can move there as `get_owner` later.
"""

from uuid import UUID

from sqlalchemy import select

from app.models.audit_run import AuditRunModel
from app.repositories.base import BaseRepository


class RunOwnerRepository(BaseRepository[AuditRunModel]):
    model = AuditRunModel

    def get_owner(self, run_id: UUID) -> str | None:
        """The run's owner (principal subject), or None for guest or missing runs."""
        stmt = select(AuditRunModel.owner).where(AuditRunModel.id == run_id)
        return self.session.scalars(stmt).first()
