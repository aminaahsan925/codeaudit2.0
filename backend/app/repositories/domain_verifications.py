"""Domain verification repository: the only code that reads/writes
`domain_verifications`.

Public methods take and return Pydantic schemas (`app.schemas.domain`);
ORM rows never leave this module. Writes are flushed, not committed: the
caller owns the transaction.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from app.models.domain_verification import DomainVerificationModel
from app.repositories.base import BaseRepository
from app.schemas.domain import DomainVerificationRecord


def _aware(value: datetime) -> datetime:
    """SQLite returns naive datetimes; stored values are always UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _to_schema(model: DomainVerificationModel) -> DomainVerificationRecord:
    return DomainVerificationRecord(
        id=model.id,
        host=model.host,
        owner=model.owner,
        token=model.token,
        created_at=_aware(model.created_at),
        expires_at=_aware(model.expires_at),
        verified_at=_aware(model.verified_at) if model.verified_at is not None else None,
    )


class DomainVerificationRepository(BaseRepository[DomainVerificationModel]):
    """Store and look up server-issued tokens per (host, owner)."""

    model = DomainVerificationModel

    def _find(self, host: str, owner: str | None) -> DomainVerificationModel | None:
        # A null owner matches guest tokens only: a signed-in caller never
        # picks up a guest token and a guest never picks up an owned one.
        owner_clause = (
            DomainVerificationModel.owner.is_(None)
            if owner is None
            else DomainVerificationModel.owner == owner
        )
        stmt = (
            select(DomainVerificationModel)
            .where(DomainVerificationModel.host == host, owner_clause)
            .order_by(DomainVerificationModel.created_at.desc())
        )
        return self.session.scalars(stmt).first()

    def find(self, host: str, owner: str | None) -> DomainVerificationRecord | None:
        """The stored token for a host and owner, or None."""
        model = self._find(host, owner)
        return _to_schema(model) if model is not None else None

    def create(
        self,
        *,
        host: str,
        owner: str | None,
        token: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> DomainVerificationRecord:
        model = self.add(
            DomainVerificationModel(
                host=host,
                owner=owner,
                token=token,
                created_at=created_at,
                expires_at=expires_at,
            )
        )
        return _to_schema(model)

    def replace_token(
        self, record_id: UUID, *, token: str, created_at: datetime, expires_at: datetime
    ) -> DomainVerificationRecord | None:
        """Swap in a fresh token and clear the verified mark."""
        model = self.get(record_id)
        if model is None:
            return None
        model.token = token
        model.created_at = created_at
        model.expires_at = expires_at
        model.verified_at = None
        self.session.flush()
        return _to_schema(model)

    def set_verified(
        self, record_id: UUID, verified_at: datetime | None
    ) -> DomainVerificationRecord | None:
        """Record a successful check (a datetime) or clear it (None)."""
        model = self.get(record_id)
        if model is None:
            return None
        model.verified_at = verified_at
        self.session.flush()
        return _to_schema(model)
