"""Domain verification endpoints: get a server-issued token, then check it.

POST /api/domains/verification returns the caller's token for the live
URL's host (created, or reused while still valid) and the one URL it must
be served at: https://<host>/.well-known/launchaudit-verification.txt.
POST /api/domains/verification/check fetches that URL now and reports
whether it serves the token. Runs verify the same way on their own, so the
check is optional; it lets the UI confirm the file before a run starts.

Tokens are scoped to the signed-in owner, or shared per host for guests.
"""

from fastapi import APIRouter

from app.api.deps import DbSession, OptionalPrincipal, SettingsDep
from app.api.routers.runs import owner_key
from app.schemas.domain import (
    DomainVerificationRequest,
    DomainVerificationStatus,
    DomainVerificationTicket,
)
from app.schemas.error import error_responses
from app.services.live.verify import check_domain_token, issue_domain_token

router = APIRouter(prefix="/domains", tags=["domains"])


@router.post(
    "/verification",
    summary="Get a domain verification token for a live URL",
    responses=error_responses(400, 401, 422),
)
def request_verification_token(
    payload: DomainVerificationRequest, session: DbSession, principal: OptionalPrincipal
) -> DomainVerificationTicket:
    ticket = issue_domain_token(session, str(payload.url), owner_key(principal))
    session.commit()
    return ticket


@router.post(
    "/verification/check",
    summary="Check that the live URL's host serves its verification token",
    responses=error_responses(400, 401, 422),
)
def check_verification(
    payload: DomainVerificationRequest,
    session: DbSession,
    settings: SettingsDep,
    principal: OptionalPrincipal,
) -> DomainVerificationStatus:
    status = check_domain_token(session, settings, str(payload.url), owner_key(principal))
    session.commit()
    return status
