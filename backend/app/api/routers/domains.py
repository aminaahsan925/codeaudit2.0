"""Domain verification endpoints: get a server-issued token, then check it.

POST /api/domains/verification returns the caller's token for the live
URL's host (created, or reused while still valid) and the one URL it must
be served at: https://<host>/.well-known/launchaudit-verification.txt.
POST /api/domains/verification/check fetches that URL now and reports
whether it serves the token. Runs verify the same way on their own, so the
check is optional; it lets the UI confirm the file before a run starts.

Tokens are scoped to the signed-in owner, or shared per host for guests.

Both endpoints are rate limited per caller (the user when signed in, else
the client IP): DOMAIN_TOKEN_RATE_LIMIT_PER_HOUR and
DOMAIN_CHECK_RATE_LIMIT_PER_HOUR, 429 rate_limited when over. A check does
a DNS lookup and an outbound fetch, so it must not be free to repeat.
"""

from fastapi import APIRouter, Request

from app.api.deps import DbSession, OptionalPrincipal, SettingsDep
from app.api.routers.runs import owner_key
from app.core.ratelimit import enforce_domain_rate_limit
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
    responses=error_responses(400, 401, 422, 429),
)
def request_verification_token(
    payload: DomainVerificationRequest,
    request: Request,
    session: DbSession,
    settings: SettingsDep,
    principal: OptionalPrincipal,
) -> DomainVerificationTicket:
    enforce_domain_rate_limit(request, settings, session, principal, "token")
    ticket = issue_domain_token(session, str(payload.url), owner_key(principal))
    session.commit()
    return ticket


@router.post(
    "/verification/check",
    summary="Check that the live URL's host serves its verification token",
    responses=error_responses(400, 401, 422, 429),
)
def check_verification(
    payload: DomainVerificationRequest,
    request: Request,
    session: DbSession,
    settings: SettingsDep,
    principal: OptionalPrincipal,
) -> DomainVerificationStatus:
    enforce_domain_rate_limit(request, settings, session, principal, "check")
    status = check_domain_token(session, settings, str(payload.url), owner_key(principal))
    session.commit()
    return status
