"""DomainVerification ORM model: one server-issued token per host and owner.

The server generates the token; the site owner proves control of the host
by serving it at https://<host>/.well-known/launchaudit-verification.txt.
A token that has never verified expires (`expires_at`) and is replaced on
the next request; once it has verified (`verified_at` set) it stays valid,
since every run re-fetches the file anyway.

`owner` is the signed-in principal's subject (the same key as
`audit_runs.owner`), or null for guests. Guest tokens are scoped by host
only: a guest has no identity, and the served file is public anyway.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DomainVerificationModel(Base):
    __tablename__ = "domain_verifications"
    __table_args__ = (UniqueConstraint("host", "owner"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    host: Mapped[str] = mapped_column(String(253), nullable=False, index=True)
    owner: Mapped[str | None] = mapped_column(String(255), nullable=True)
    token: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
