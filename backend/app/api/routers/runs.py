"""Audit run endpoints: create, read, list, rerun, artifacts.

POST /api/runs accepts guests (no auth) and owners (a valid session or
bearer token makes the run owned). The pipeline runs as a FastAPI
BackgroundTask; the response returns the run with status queued. Journey
credentials are passed to the background task in memory only and are
never persisted.

Access: a run with an owner is visible only to that owner; anyone else
gets the same 404 as a missing run, so existence never leaks. A guest run
(no owner) stays readable by its id, the only handle a guest has. Journey
screenshots are also served to anyone holding the run's share token.

Domain verification uses the server-issued token stored for the live
URL's host and the run owner (see the domains router); no token is
accepted from the client.
"""

from __future__ import annotations

import hmac
import secrets
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import HttpUrl
from sqlalchemy.orm import Session

from app.api.deps import (
    CurrentPrincipal,
    DbSession,
    OptionalPrincipal,
    SettingsDep,
    bearer_scheme,
)
from app.core.errors import AppError, NotFoundError
from app.core.ratelimit import enforce_audit_rate_limit
from app.core.security import Principal
from app.repositories.audit_runs import AuditRunRepository
from app.repositories.run_owners import RunOwnerRepository
from app.schemas.audit_run import AuditRun
from app.schemas.error import error_responses
from app.schemas.run_create import RerunRequest
from app.services.live.verify import stored_domain_token
from app.services.runs import execute_run, validate_github_url
from app.services.runs.maintenance import fail_if_stale, fail_stale_runs
from app.services.storage import (
    ARTIFACT_MISSING_CODE,
    ARTIFACT_MISSING_MESSAGE,
    copy_upload_zip,
    find_upload_zip,
    is_screenshot_name,
    resolve_screenshot,
    save_upload_zip,
)

router = APIRouter(prefix="/runs", tags=["runs"])

RUN_NOT_FOUND = "Audit run not found."
UPLOAD_GONE_MESSAGE = (
    "The uploaded code for this run is no longer stored. "
    "Start a new audit and upload the zip again."
)


# ------------------------------------------------------------ ownership
# Every ownership decision in the run, report and domain routers goes
# through these helpers, so changing what identifies an owner (e.g. the
# session subject becoming the user id) is a change in one place.


def owner_key(principal: Principal | None) -> str | None:
    """The owner value stored on runs and domain tokens for this caller."""
    return principal.subject if principal is not None else None


def is_run_owner(owner: str | None, principal: Principal | None) -> bool:
    """True when `principal` is the run's recorded owner."""
    key = owner_key(principal)
    return owner is not None and key is not None and hmac.compare_digest(key, owner)


def share_token_matches(run: AuditRun, token: str | None) -> bool:
    """Constant-time check of a presented share token against the run's."""
    if not token or not run.share_token:
        return False
    return hmac.compare_digest(token.encode(), run.share_token.encode())


def load_run_for_caller(
    session: Session,
    run_id: UUID,
    principal: Principal | None,
    *,
    share_token: str | None = None,
    not_found_message: str = RUN_NOT_FOUND,
) -> tuple[AuditRun, str | None]:
    """The run and its owner, if this caller may see it; else 404.

    Allowed: anyone for a guest run (no owner), the owner for an owned
    run, and anyone presenting the run's share token when the endpoint
    accepts one. Everyone else gets the same 404 as a missing run.
    """
    run = AuditRunRepository(session).get(run_id)
    if run is None:
        raise NotFoundError(not_found_message)
    owner = RunOwnerRepository(session).get_owner(run_id)
    if owner is None or is_run_owner(owner, principal) or share_token_matches(run, share_token):
        return run, owner
    raise NotFoundError(not_found_message)


def run_for_caller(run: AuditRun, owner: str | None, principal: Principal | None) -> AuditRun:
    """The run as this caller may see it: the share token only goes to the
    owner (or, for a guest run, to the id holder, who created it)."""
    if owner is None or is_run_owner(owner, principal):
        return run
    return run.model_copy(update={"share_token": None})


# -------------------------------------------------------------- helpers


def _check_journey_credentials(journey_email: str | None, journey_password: str | None) -> None:
    """Journey credentials come as a pair, or not at all."""
    if bool(journey_email) != bool(journey_password):
        raise AppError("Provide both a journey email and password, or neither.")


@router.post(
    "",
    status_code=201,
    summary="Start an audit run",
    responses=error_responses(400, 401, 422, 429),
)
async def create_run(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: SettingsDep,
    session: DbSession,
    principal: OptionalPrincipal,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    project_name: Annotated[str, Form(min_length=1, max_length=200)],
    repo_url: Annotated[HttpUrl | None, Form()] = None,
    live_url: Annotated[HttpUrl | None, Form()] = None,
    zip_file: Annotated[UploadFile | None, File()] = None,
    journey_email: Annotated[str | None, Form(max_length=320)] = None,
    journey_password: Annotated[str | None, Form(max_length=1024)] = None,
) -> AuditRun:
    if repo_url is None and zip_file is None:
        raise AppError("Provide a GitHub repo URL or upload a zip file.")
    if repo_url is not None and validate_github_url(str(repo_url)) is None:
        raise AppError("The repo URL must be an https GitHub URL.")
    if zip_file is not None and not (zip_file.filename or "").lower().endswith(".zip"):
        raise AppError("The uploaded file must be a .zip file.")
    _check_journey_credentials(journey_email, journey_password)
    # Rate limit after validation, so bad requests do not consume quota.
    enforce_audit_rate_limit(request, settings, session, principal, credentials)

    owner = owner_key(principal)
    run_id = uuid4()
    run = AuditRun(
        id=run_id,
        project_name=project_name,
        repo_url=repo_url,
        live_url=live_url,
        share_token=secrets.token_urlsafe(32),
        is_guest=owner is None,
    )
    created = AuditRunRepository(session).create(run, owner=owner)
    domain_token = stored_domain_token(session, str(live_url) if live_url else None, owner)
    session.commit()

    upload_path = None
    if zip_file is not None:
        upload_path = save_upload_zip(settings, run_id, await zip_file.read())

    background_tasks.add_task(
        execute_run,
        run_id,
        settings,
        None,
        upload_path=upload_path,
        journey_email=journey_email,
        journey_password=journey_password,
        domain_token=domain_token,
    )
    return created


@router.get("", summary="List my audit runs", responses=error_responses(401))
def list_runs(
    principal: CurrentPrincipal, session: DbSession, settings: SettingsDep
) -> list[AuditRun]:
    runs = AuditRunRepository(session).list_by_owner(owner_key(principal) or "")
    return fail_stale_runs(session, runs, settings)


@router.get("/{run_id}", summary="Get an audit run", responses=error_responses(404))
def get_run(
    run_id: UUID, session: DbSession, settings: SettingsDep, principal: OptionalPrincipal
) -> AuditRun:
    run, owner = load_run_for_caller(session, run_id, principal)
    # A run orphaned by a restart reads as failed instead of running forever.
    run = fail_if_stale(session, run, settings)
    return run_for_caller(run, owner, principal)


@router.post(
    "/{run_id}/rerun",
    status_code=201,
    summary="Re-run an audit after fixes",
    responses=error_responses(400, 401, 404, 422, 429),
)
async def rerun_run(
    run_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    settings: SettingsDep,
    session: DbSession,
    principal: OptionalPrincipal,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    payload: RerunRequest | None = None,
) -> AuditRun:
    original, owner = load_run_for_caller(session, run_id, principal)
    rerun = payload or RerunRequest()
    _check_journey_credentials(rerun.journey_email, rerun.journey_password)
    is_zip_run = original.repo_url is None
    if is_zip_run and find_upload_zip(settings, run_id) is None:
        raise AppError(UPLOAD_GONE_MESSAGE)
    enforce_audit_rate_limit(request, settings, session, principal, credentials)

    # The rerun belongs to the original owner (never re-assigned to the
    # caller); a guest run's rerun is a guest run.
    new_id = uuid4()
    new_run = AuditRun(
        id=new_id,
        project_name=original.project_name,
        repo_url=original.repo_url,
        live_url=original.live_url,
        share_token=secrets.token_urlsafe(32),
        is_guest=owner is None,
        previous_run_id=original.id,
    )
    created = AuditRunRepository(session).create(new_run, owner=owner)
    live_url = str(original.live_url) if original.live_url is not None else None
    domain_token = stored_domain_token(session, live_url, owner)

    upload_path = None
    if is_zip_run:
        # Zip rerun: re-use the stored upload, server-side only.
        upload_path = copy_upload_zip(settings, run_id, new_id)
        if upload_path is None:  # removed since the check above
            session.rollback()
            raise AppError(UPLOAD_GONE_MESSAGE)
    session.commit()

    background_tasks.add_task(
        execute_run,
        new_id,
        settings,
        None,
        upload_path=upload_path,
        journey_email=rerun.journey_email,
        journey_password=rerun.journey_password,
        domain_token=domain_token,
    )
    return run_for_caller(created, owner, principal)


@router.get(
    "/{run_id}/artifacts/{name}",
    summary="Get a run artifact",
    responses=error_responses(404),
)
def get_artifact(
    run_id: UUID,
    name: str,
    session: DbSession,
    settings: SettingsDep,
    principal: OptionalPrincipal,
    token: Annotated[str | None, Query(description="Share token for public access")] = None,
) -> Response:
    load_run_for_caller(
        session, run_id, principal, share_token=token, not_found_message="Artifact not found."
    )
    # Only journey screenshots are downloadable. The stored upload zip
    # holds the user's full source and must never be served over HTTP.
    if not is_screenshot_name(name):
        raise NotFoundError("Artifact not found.")
    path = resolve_screenshot(settings, run_id, name)
    if path is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": ARTIFACT_MISSING_CODE, "message": ARTIFACT_MISSING_MESSAGE}},
        )
    return FileResponse(path, media_type="image/png")
