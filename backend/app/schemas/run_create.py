"""Request schemas for the audit-run endpoints."""

from pydantic import BaseModel, Field


class RerunRequest(BaseModel):
    """Fresh per-run inputs for a rerun.

    Journey credentials are never persisted: a rerun copies only the
    project name, repo URL and live URL from the original run, so the
    caller supplies fresh credentials here. Domain verification is
    server-issued and looked up per owner and host, so no token is sent.
    """

    journey_email: str | None = Field(default=None, max_length=320)
    journey_password: str | None = Field(default=None, max_length=1024)
