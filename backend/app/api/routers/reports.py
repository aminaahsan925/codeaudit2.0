"""Report routes: full report JSON, public share link, PDF export.

Access follows the run rules (see the runs router): an owned run's report
and PDF are for its owner only, a guest run's report is readable by run
id. A valid share token opens the shared report and the PDF for anyone.
The share token itself is never included in the shared report.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.api.deps import DbSession, OptionalPrincipal, SettingsDep, bearer_scheme
from app.api.routers.runs import (
    is_run_owner,
    load_run_for_caller,
    run_for_caller,
    share_token_matches,
)
from app.core.config import Settings
from app.core.errors import NotFoundError, UnauthorizedError
from app.core.security import Principal, verify_bearer_token
from app.repositories.audit_runs import AuditRunRepository
from app.repositories.findings import FindingRepository
from app.repositories.run_owners import RunOwnerRepository
from app.schemas.audit_run import AuditRun
from app.schemas.error import error_responses
from app.schemas.report import ReportResponse
from app.services.report.pdf import render_report_pdf
from app.services.report.report import build_report
from app.services.runs.maintenance import fail_if_stale

router = APIRouter(tags=["reports"])

REPORT_NOT_FOUND = "Report not found."


def _report_for_run(session: Session, run: AuditRun) -> ReportResponse:
    findings = FindingRepository(session).list_for_run(run.id)
    previous_run: AuditRun | None = None
    previous_findings: list | None = None
    if run.previous_run_id is not None:
        previous_run = AuditRunRepository(session).get(run.previous_run_id)
        if previous_run is not None:
            previous_findings = FindingRepository(session).list_for_run(previous_run.id)
    return build_report(run, findings, run.journey_steps, previous_run, previous_findings)


@router.get(
    "/runs/{run_id}/report",
    summary="Full report for a run",
    response_model=ReportResponse,
    responses=error_responses(404),
)
def get_run_report(
    run_id: UUID, session: DbSession, settings: SettingsDep, principal: OptionalPrincipal
) -> ReportResponse:
    run, owner = load_run_for_caller(session, run_id, principal, not_found_message=REPORT_NOT_FOUND)
    run = fail_if_stale(session, run, settings)
    return _report_for_run(session, run_for_caller(run, owner, principal))


@router.get(
    "/reports/shared/{token}",
    summary="Full report by share token (public)",
    response_model=ReportResponse,
    responses=error_responses(404),
)
def get_shared_report(token: str, session: DbSession, settings: SettingsDep) -> ReportResponse:
    run = AuditRunRepository(session).get_by_share_token(token)
    if run is None:
        raise NotFoundError(REPORT_NOT_FOUND)
    run = fail_if_stale(session, run, settings)
    # The viewer already holds the token; echoing it back would put it in
    # every cached or forwarded copy of the report JSON.
    return _report_for_run(session, run.model_copy(update={"share_token": None}))


def _pdf_authorized(
    settings: Settings,
    credentials: HTTPAuthorizationCredentials | None,
    token: str | None,
    run: AuditRun,
    owner: str | None,
    principal: Principal | None,
) -> bool:
    """The owner, a matching share token, or (for a run without an owner
    only) the development bearer stub outside production."""
    if share_token_matches(run, token):
        return True
    if owner is not None:
        return is_run_owner(owner, principal)
    if not settings.is_production:
        presented = credentials.credentials if credentials is not None else None
        return verify_bearer_token(presented, settings.api_auth_token)
    return False


@router.get(
    "/runs/{run_id}/report.pdf",
    summary="Report PDF for a run",
    responses=error_responses(401, 404),
)
def get_run_report_pdf(
    run_id: UUID,
    session: DbSession,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    principal: OptionalPrincipal,
    token: Annotated[str | None, Query(description="Share token for public access")] = None,
) -> Response:
    run = AuditRunRepository(session).get(run_id)
    if run is None:
        raise NotFoundError(REPORT_NOT_FOUND)
    owner = RunOwnerRepository(session).get_owner(run_id)
    if not _pdf_authorized(settings, credentials, token, run, owner, principal):
        if owner is not None:
            # Someone else's run: indistinguishable from a missing one.
            raise NotFoundError(REPORT_NOT_FOUND)
        raise UnauthorizedError("A valid bearer token or share token is required.")
    pdf = render_report_pdf(_report_for_run(session, run.model_copy(update={"share_token": None})))
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="launchaudit-report-{run_id}.pdf"'},
    )
