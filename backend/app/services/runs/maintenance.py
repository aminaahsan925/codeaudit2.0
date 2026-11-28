"""Run reliability: the startup sweep and stale-run detection.

Audits run as background tasks inside the API process, so a restart, a
revision change or a scale-in kills them mid-flight. Two guards keep such
runs from showing "running" forever:

- `run_startup_maintenance` (called once from the app lifespan) fails runs
  left queued or running by a previous process. A run that showed life in
  the last two heartbeat intervals is spared: it belongs to another live
  replica, and the stale check below catches it if that replica dies too.
- `fail_if_stale` (call it wherever a run is read for a client) fails an
  active run whose heartbeat is older than `run_stale_after_seconds`, or
  that has run longer than `run_timeout_seconds`.

Both use guarded updates, so a run that just finished or just heartbeated
is never failed by mistake.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db import get_sessionmaker
from app.repositories.audit_runs import AuditRunRepository
from app.schemas.audit_run import AuditRun, AuditRunStatus

from .runner import TIMEOUT_MESSAGE

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = "The audit was interrupted by a server restart. Run it again."
STALE_MESSAGE = "The audit stopped responding and was stopped. Run it again."

ACTIVE = (AuditRunStatus.QUEUED, AuditRunStatus.RUNNING)
# How many missed heartbeats make a run "not owned by a live process" at startup.
STARTUP_SPARE_HEARTBEATS = 2

SessionFactory = Callable[[], Session]


def run_startup_maintenance(
    settings: Settings,
    *,
    session_factory: SessionFactory | None = None,
    now: datetime | None = None,
) -> int:
    """Fail runs a previous process left queued or running. Never raises.

    Returns how many runs were failed. Skipped in the test environment
    unless a session factory is injected: tests build apps without a
    shared database.
    """
    if session_factory is None and settings.environment == "test":
        return 0
    try:
        now = now or datetime.now(UTC)
        spare = timedelta(seconds=STARTUP_SPARE_HEARTBEATS * settings.run_heartbeat_seconds)
        factory = session_factory or get_sessionmaker()
        with factory() as session:
            count = AuditRunRepository(session).fail_active_runs(
                error=INTERRUPTED_MESSAGE,
                finished_at=now,
                last_seen_before=now - spare,
            )
            session.commit()
    except Exception as exc:  # startup must never fail because of the sweep
        # Class name only: driver messages can carry connection details.
        logger.warning("Startup run sweep skipped (%s).", type(exc).__name__)
        return 0
    if count:
        logger.info("Startup run sweep failed %d interrupted run(s).", count)
    return count


def _stale_reason(run: AuditRun, settings: Settings, now: datetime) -> str | None:
    if run.status not in ACTIVE:
        return None
    timeout = timedelta(seconds=settings.run_timeout_seconds)
    started = run.started_at
    if run.status == AuditRunStatus.RUNNING and started is not None and started < now - timeout:
        return TIMEOUT_MESSAGE
    last_seen = run.heartbeat_at or run.started_at
    stale_after = timedelta(seconds=settings.run_stale_after_seconds)
    if last_seen is not None and last_seen < now - stale_after:
        return STALE_MESSAGE
    return None


def fail_if_stale(
    session: Session,
    run: AuditRun,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> AuditRun:
    """Return `run`, failed first if it is stale or over its time limit.

    Commits on the given session when it fails the run. Any database error
    is logged and the run is returned unchanged, so a read never breaks.
    """
    now = now or datetime.now(UTC)
    reason = _stale_reason(run, settings, now)
    if reason is None:
        return run
    repo = AuditRunRepository(session)
    try:
        if reason == TIMEOUT_MESSAGE:
            failed = repo.fail_if_active(
                run.id,
                error=reason,
                finished_at=now,
                started_before=now - timedelta(seconds=settings.run_timeout_seconds),
            )
        else:
            failed = repo.fail_if_active(
                run.id,
                error=reason,
                finished_at=now,
                last_seen_before=now - timedelta(seconds=settings.run_stale_after_seconds),
            )
        session.commit()
        if failed:
            logger.info("Run %s marked failed: %s", run.id, reason)
        return repo.reload(run.id) or run
    except Exception as exc:  # a read must not fail because the sweep did
        logger.warning("Run %s: stale check skipped (%s).", run.id, type(exc).__name__)
        session.rollback()
        return run


def fail_stale_runs(
    session: Session, runs: Sequence[AuditRun], settings: Settings
) -> list[AuditRun]:
    """`fail_if_stale` over a list of runs (e.g. the runs list endpoint)."""
    now = datetime.now(UTC)
    return [fail_if_stale(session, run, settings, now=now) for run in runs]
