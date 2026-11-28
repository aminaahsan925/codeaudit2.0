"""Schemas for server-issued domain verification tokens.

Flow: the client asks for a token for its live URL, the site owner serves
it at `file_url`, and every run (or an explicit check) fetches exactly
that URL. Mirrors `docs/api-contract.md` (Domain verification).
"""

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, HttpUrl

_RESPONSE_CONFIG = ConfigDict(json_schema_serialization_defaults_required=True)


class DomainVerificationRecord(BaseModel):
    """One stored token, as the repository returns it (never sent to clients)."""

    id: UUID
    host: str
    owner: str | None
    token: str
    created_at: AwareDatetime
    expires_at: AwareDatetime
    verified_at: AwareDatetime | None = None


class DomainVerificationRequest(BaseModel):
    """The live URL whose host should be verified. Only the host is used."""

    model_config = ConfigDict(extra="forbid")

    url: HttpUrl


class DomainVerificationTicket(BaseModel):
    """The token to serve and the one URL it must be served at."""

    model_config = _RESPONSE_CONFIG

    host: str
    token: str
    file_url: str
    # When an unverified token stops being accepted; null once verified.
    expires_at: AwareDatetime | None = None
    verified: bool = False


class DomainVerificationStatus(BaseModel):
    """Result of fetching `file_url` and comparing it with the stored token."""

    model_config = _RESPONSE_CONFIG

    host: str
    file_url: str
    verified: bool
    verified_at: AwareDatetime | None = None
