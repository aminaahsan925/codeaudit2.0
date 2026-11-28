"""Audit-run orchestrator: code scan, live checks, journey, AI review, score.

`execute_run` drives one run from queued to succeeded or failed, updating
the run row after every stage. It runs in a background thread (a FastAPI
BackgroundTask) and opens a fresh DB session per step, so a long pipeline
never holds a session open.

Scanned code is read, never run, never imported. Clones and extracted
trees live in a `code_workspace()` temp dir that is deleted when the run
finishes, success or fail. Journey credentials and the domain token exist only in memory for
the run and are never persisted.

Progress: 5 running, 15 code fetched, 40 code scan done, 60 live checks
done, 80 journey done, 85 dedupe done, 90 AI review done, 100 finished.
On failure the status becomes failed with a safe user-facing message and
progress stays where it was.

Reliability: while the pipeline runs, a guard thread writes a heartbeat at
least every `run_heartbeat_seconds` and fails the run once it exceeds
`run_timeout_seconds`. The pipeline checks the guard between stages and
stops at the next checkpoint; results that arrive after the run was failed
are dropped (finishing is a guarded update on status "running").

Coverage: the finished run records what was checked (code, live site,
journey) and why a stage was skipped. A live URL that was given but not
checked caps the verdict at "fix first".
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db import get_sessionmaker
from app.repositories.audit_runs import AuditRunRepository
from app.repositories.findings import FindingRepository, finding_key_for
from app.schemas.audit_run import AuditRun, JourneySkippedReason, LiveSkippedReason
from app.schemas.finding import Finding, FindingStatus
from app.services.journeys import JourneyCredentials, run_journey
from app.services.journeys.runner import JourneyTargetBlockedError
from app.services.live import loopback_allowed, run_live_checks_detailed, verify_domain
from app.services.report.scoring import compute_risk, verdict_for_run
from app.services.scan import ScanLimitError, dedupe_findings, run_code_scan
from app.services.storage import run_artifact_dir

from .code_input import (
    CodeInputError,
    clone_repo,
    code_workspace,
    extract_zip,
    validate_github_url,
)

logger = logging.getLogger(__name__)

# Review functions take the findings and either mutate them in place
# (returning None) or return the reviewed list.
ReviewFn = Callable[[list[Finding]], list[Finding] | None]
SessionFactory = Callable[[], Session]

GENERIC_FAILURE_MESSAGE = "The audit could not finish. Try running it again."
TIMEOUT_MESSAGE = "The audit took too long and was stopped."
TOO_LARGE_MESSAGE = (
    "This repo is too large to scan (more than 2,000 files or 50 MB). "
    "Upload a zip of just your app."
)
SKIPPED_NOT_VERIFIED = "domain not verified"

# Monotonic clock for run deadlines; tests swap it to avoid real sleeps.
_clock: Callable[[], float] = time.monotonic


class RunTimedOutError(Exception):
    """The run passed its time limit; stop at this checkpoint."""


class RunAbandonedError(Exception):
    """The run is no longer active (failed elsewhere); stop quietly."""


@dataclass
class Coverage:
    """What one run actually checked, stored on the run when it finishes."""

    code_checked: bool = False
    live_checked: bool = False
    live_skipped_reason: LiveSkippedReason | None = None
    journey_ran: bool = False
    journey_skipped_reason: JourneySkippedReason | None = None


def _make_session(session_factory: SessionFactory | None) -> Session:
    maker = session_factory or get_sessionmaker()
    return maker()


def _load_run(session_factory: SessionFactory | None, run_id: UUID) -> AuditRun | None:
    with _make_session(session_factory) as session:
        return AuditRunRepository(session).get(run_id)


def _fail_run(session_factory: SessionFactory | None, run_id: UUID, message: str) -> bool:
    """Mark an active run failed with a safe message, keeping its progress.

    A run that is already failed or finished keeps its first outcome, so a
    timeout message is never overwritten by a later generic failure.
    """
    try:
        with _make_session(session_factory) as session:
            failed = AuditRunRepository(session).fail_if_active(
                run_id, error=message, finished_at=datetime.now(UTC)
            )
            session.commit()
            return failed
    except Exception:  # the failure update itself failed; log and move on
        logger.exception("Audit run %s: could not record the failure.", run_id)
        return False


class _RunGuard:
    """Heartbeat and time limit for one run, on a daemon thread.

    The thread writes `heartbeat_at` every `run_heartbeat_seconds` and, at
    the deadline, fails the run with TIMEOUT_MESSAGE. The pipeline calls
    `check()` between stages to stop cooperatively. If a heartbeat finds
    the run no longer active (a stale check failed it), the guard marks it
    abandoned so the pipeline stops too.
    """

    def __init__(
        self, run_id: UUID, settings: Settings, session_factory: SessionFactory | None
    ) -> None:
        self.run_id = run_id
        self.session_factory = session_factory
        self.interval = float(settings.run_heartbeat_seconds)
        self.deadline = _clock() + settings.run_timeout_seconds
        self._stop = threading.Event()
        self._timed_out = threading.Event()
        self._abandoned = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"run-guard-{run_id}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def expired(self) -> bool:
        return self._timed_out.is_set() or _clock() >= self.deadline

    def check(self) -> None:
        """Raise if the run must stop: over its time limit, or abandoned."""
        if self.expired():
            raise RunTimedOutError
        if self._abandoned.is_set():
            raise RunAbandonedError

    def _loop(self) -> None:
        while True:
            remaining = self.deadline - _clock()
            if remaining <= 0:
                self._expire()
                return
            if self._stop.wait(min(self.interval, remaining)):
                return
            if _clock() >= self.deadline:
                self._expire()
                return
            self._beat()
            if self._abandoned.is_set():
                return

    def _beat(self) -> None:
        try:
            with _make_session(self.session_factory) as session:
                alive = AuditRunRepository(session).touch_heartbeat(
                    self.run_id, at=datetime.now(UTC)
                )
                session.commit()
        except Exception:  # a missed heartbeat is not fatal; the next one may land
            logger.warning("Audit run %s: heartbeat could not be written.", self.run_id)
            return
        if not alive:
            self._abandoned.set()

    def _expire(self) -> None:
        self._timed_out.set()
        if _fail_run(self.session_factory, self.run_id, TIMEOUT_MESSAGE):
            logger.warning("Audit run %s: stopped after its time limit.", self.run_id)


def _progress(
    session_factory: SessionFactory | None, guard: _RunGuard, run_id: UUID, progress: int
) -> None:
    """Checkpoint, then record progress (which also counts as a heartbeat)."""
    guard.check()
    with _make_session(session_factory) as session:
        alive = AuditRunRepository(session).record_progress(
            run_id, progress=progress, at=datetime.now(UTC)
        )
        session.commit()
    if not alive:
        raise RunAbandonedError


def _is_loopback_or_private_host(hostname: str) -> bool:
    """True for localhost, .local names, and loopback/private IPs.

    No DNS lookup is performed: only literal addresses and local names are
    classified here, so a public hostname is never treated as local.
    """
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
    )


def _fetch_code(run: AuditRun, upload_path: Path | None, tmp_path: Path) -> Path:
    """Fetch the run's code tree into a temp dir. Raises CodeInputError."""
    if run.repo_url is not None:
        url = str(run.repo_url)
        if validate_github_url(url) is None:
            raise CodeInputError("The repo URL must be an https GitHub URL.")
        target = tmp_path / "repo"
        clone_repo(url, target)
        return target
    if upload_path is not None:
        target = tmp_path / "upload"
        extract_zip(upload_path, target)
        return target
    raise CodeInputError("No code was provided for this run.")


def _verify_live_domain(
    run: AuditRun,
    settings: Settings,
    session_factory: SessionFactory | None,
    domain_token: str | None,
) -> bool:
    """Whether the run's live URL may be probed.

    A loopback or private target counts as verified when loopback checks
    are enabled outside production; otherwise the domain token must
    verify. The run row is marked verified when the check passes. Both
    live checks and the journey use this one outcome: an unverified
    domain is never probed and never driven in a browser.
    """
    if run.live_url is None:
        return False
    live_url = str(run.live_url)
    host = urlparse(live_url).hostname or ""
    verified = False
    if _is_loopback_or_private_host(host) and loopback_allowed(settings):
        verified = True
        logger.info("Run %s: live target is local, treated as verified.", run.id)
    elif domain_token:
        verified = verify_domain(live_url, domain_token, settings)
    if verified:
        _update_domain_verified(session_factory, run.id)
    return verified


def _live_stage(
    run: AuditRun,
    settings: Settings,
    journey_email: str | None,
    journey_password: str | None,
    verified: bool,
) -> tuple[list[Finding], LiveSkippedReason | None]:
    """Live findings and the skip reason (None when the checks ran).

    Live checks run only on a verified domain. An unverified domain is
    skipped, never probed. An unreachable or blocked site, or a crash in
    the checks, is "live_checks_failed": the site was not checked.
    """
    if run.live_url is None:
        return [], LiveSkippedReason.NO_LIVE_URL
    if not verified:
        logger.info("Run %s: live checks skipped (%s).", run.id, SKIPPED_NOT_VERIFIED)
        return [], LiveSkippedReason.DOMAIN_NOT_VERIFIED
    live_url = str(run.live_url)
    try:
        result = run_live_checks_detailed(live_url, settings, True, journey_email, journey_password)
    except Exception:  # a failed live stage never fails the audit
        logger.exception("Run %s: live checks could not finish.", run.id)
        return [], LiveSkippedReason.LIVE_CHECKS_FAILED
    if result.status == "skipped":
        logger.info("Run %s: live checks skipped (%s).", run.id, result.skipped_reason)
        return result.findings, LiveSkippedReason.LIVE_CHECKS_FAILED
    return result.findings, None


def _update_domain_verified(session_factory: SessionFactory | None, run_id: UUID) -> None:
    with _make_session(session_factory) as session:
        AuditRunRepository(session).update_domain_verified(run_id, verified=True)
        session.commit()


def _journey_stage(
    run: AuditRun,
    settings: Settings,
    session_factory: SessionFactory | None,
    guard: _RunGuard,
    journey_email: str | None,
    journey_password: str | None,
    verified: bool,
) -> tuple[list[Finding], JourneySkippedReason | None]:
    """Journey findings and the skip reason (None when the journey ran).

    The journey needs a live URL, a verified domain and a test login:
    the server never signs up, logs in, or clicks Pay on a site the
    submitter has not proven they own. Its steps are stored on the run,
    and finding screenshot names are prefixed with the run's artifact URL.
    """
    if run.live_url is None:
        logger.info("Run %s: journey skipped (no live URL).", run.id)
        return [], JourneySkippedReason.NO_LIVE_URL
    if not verified:
        logger.info("Run %s: journey skipped (%s).", run.id, SKIPPED_NOT_VERIFIED)
        return [], JourneySkippedReason.DOMAIN_NOT_VERIFIED
    if not journey_email or not journey_password:
        logger.info("Run %s: journey skipped (no test login).", run.id)
        return [], JourneySkippedReason.NO_TEST_LOGIN
    artifact_dir = run_artifact_dir(settings, run.id)
    try:
        result = run_journey(
            str(run.live_url),
            JourneyCredentials(email=journey_email, password=journey_password),
            artifact_dir,
            settings,
        )
    except JourneyTargetBlockedError:
        logger.info("Run %s: journey skipped (target blocked).", run.id)
        return [], JourneySkippedReason.JOURNEY_FAILED
    except Exception:  # a failed journey never fails the audit
        logger.exception("Run %s: journey could not finish.", run.id)
        return [], JourneySkippedReason.JOURNEY_FAILED
    guard.check()
    steps = [step.model_dump(mode="json") for step in result.steps]
    with _make_session(session_factory) as session:
        AuditRunRepository(session).update_journey_steps(run.id, steps)
        session.commit()
    prefix = f"/api/runs/{run.id}/artifacts/"
    findings: list[Finding] = []
    for finding in result.findings:
        screenshot = finding.evidence.screenshot_url
        if screenshot is None:
            findings.append(finding)
            continue
        evidence = finding.evidence.model_copy(update={"screenshot_url": prefix + screenshot})
        findings.append(finding.model_copy(update={"evidence": evidence}))
    if result.skipped_reason is not None:
        # The journey did not apply (e.g. the app has no shop /signup page):
        # its steps are kept for the report, but it did not run.
        logger.info("Run %s: journey skipped (not a shop app).", run.id)
        return findings, JourneySkippedReason.NO_SHOP_SIGNUP
    return findings, None


def _ai_review_stage(
    findings: list[Finding], settings: Settings, review_fn: ReviewFn | None
) -> list[Finding]:
    """AI review, or the findings unchanged when review is unavailable.

    AI review never fails the run: an import failure, a missing module, or
    a review error all fall through to the unreviewed findings. An injected
    `review_fn` takes findings only; the real `review_findings` also needs
    settings (for provider keys), so it is called with both.
    """
    if review_fn is not None:
        try:
            reviewed = review_fn(findings)
        except Exception:  # AI review never fails the audit
            logger.exception("AI review failed; continuing with unreviewed findings.")
            return findings
        return list(reviewed) if reviewed is not None else findings
    try:
        from app.services.ai.review import review_findings
    except ImportError:
        logger.warning("AI review is not available; continuing without it.")
        return findings
    try:
        reviewed = review_findings(findings, settings)
    except Exception:  # AI review never fails the audit
        logger.exception("AI review failed; continuing with unreviewed findings.")
        return findings
    return list(reviewed) if reviewed is not None else findings


def _finish_run(
    session_factory: SessionFactory | None,
    run: AuditRun,
    findings: list[Finding],
    coverage: Coverage,
) -> None:
    """Finish the run, persist findings, mark resolved rerun findings fixed.

    One transaction that starts with a guarded update: a run that was
    failed meanwhile (timeout, stale check) keeps its failure, and the late
    findings are dropped (raises RunAbandonedError).
    """
    risk = compute_risk(findings)
    verdict = verdict_for_run(
        risk, live_requested=run.live_url is not None, live_checked=coverage.live_checked
    )
    with _make_session(session_factory) as session:
        runs = AuditRunRepository(session)
        finished = runs.complete_run(
            run.id,
            verdict=verdict,
            risk_score=risk,
            finished_at=datetime.now(UTC),
            code_checked=coverage.code_checked,
            live_checked=coverage.live_checked,
            live_skipped_reason=coverage.live_skipped_reason,
            journey_ran=coverage.journey_ran,
            journey_skipped_reason=coverage.journey_skipped_reason,
        )
        if not finished:
            session.rollback()
            raise RunAbandonedError
        findings_repo = FindingRepository(session)
        findings_repo.create_many(run.id, findings)
        if run.previous_run_id is not None:
            # Rerun diff: previous findings absent now are resolved. The
            # report worker's diff_runs does not exist yet, so the key
            # comparison is inline (same stable keys as finding_key_for).
            current_keys = {finding_key_for(finding) for finding in findings}
            previous = findings_repo.list_for_run(run.previous_run_id)
            for old_finding in previous:
                if (
                    finding_key_for(old_finding) not in current_keys
                    and old_finding.status != FindingStatus.FIXED
                ):
                    findings_repo.update_status(old_finding.id, status=FindingStatus.FIXED)
        session.commit()


def _run_pipeline(
    run: AuditRun,
    settings: Settings,
    review_fn: ReviewFn | None,
    session_factory: SessionFactory | None,
    guard: _RunGuard,
    upload_path: Path | None,
    journey_email: str | None,
    journey_password: str | None,
    domain_token: str | None,
) -> None:
    run_id = run.id
    coverage = Coverage()
    with code_workspace() as workspace:
        tree = _fetch_code(run, upload_path, workspace)
        _progress(session_factory, guard, run_id, 15)
        code_findings = run_code_scan(
            tree, exclude_patterns=settings.scan_exclude_patterns
        ).findings
        coverage.code_checked = True
        _progress(session_factory, guard, run_id, 40)
        verified = _verify_live_domain(run, settings, session_factory, domain_token)
        guard.check()
        live_findings, coverage.live_skipped_reason = _live_stage(
            run, settings, journey_email, journey_password, verified
        )
        coverage.live_checked = coverage.live_skipped_reason is None
        _progress(session_factory, guard, run_id, 60)
        journey_findings, coverage.journey_skipped_reason = _journey_stage(
            run, settings, session_factory, guard, journey_email, journey_password, verified
        )
        coverage.journey_ran = coverage.journey_skipped_reason is None
        _progress(session_factory, guard, run_id, 80)
        findings = dedupe_findings(code_findings + live_findings + journey_findings)
        _progress(session_factory, guard, run_id, 85)
        findings = _ai_review_stage(findings, settings, review_fn)
        _progress(session_factory, guard, run_id, 90)
    guard.check()
    _finish_run(session_factory, run, findings, coverage)


def _start_run(session_factory: SessionFactory | None, run_id: UUID) -> bool:
    """Move the run from queued to running. False when it is not queued."""
    with _make_session(session_factory) as session:
        started = AuditRunRepository(session).start_run(
            run_id, started_at=datetime.now(UTC), progress=5
        )
        session.commit()
    return started


def execute_run(
    run_id: UUID,
    settings: Settings,
    review_fn: ReviewFn | None = None,
    *,
    session_factory: SessionFactory | None = None,
    upload_path: Path | None = None,
    journey_email: str | None = None,
    journey_password: str | None = None,
    domain_token: str | None = None,
) -> None:
    """Run one audit to completion, updating the run row as stages finish.

    `upload_path` is the saved zip for upload runs (the router stores it at
    artifact_dir/{run_id}/upload.zip before starting this task); repo runs
    re-fetch from the run's repo_url. Journey credentials and the domain
    token are in-memory only and are never persisted. When `review_fn` is
    None, the AI review module is imported lazily and skipped if absent.
    Only a queued run is started; a run in any other state is left alone.
    """
    try:
        run = _load_run(session_factory, run_id)
    except Exception:  # nothing to update without a session
        logger.exception("Audit run %s: could not load the run.", run_id)
        return
    if run is None:
        logger.warning("Audit run %s not found; skipping.", run_id)
        return
    try:
        started = _start_run(session_factory, run_id)
    except Exception:  # could not even mark it running
        logger.exception("Audit run %s: could not start.", run_id)
        _fail_run(session_factory, run_id, GENERIC_FAILURE_MESSAGE)
        return
    if not started:
        logger.info("Audit run %s is no longer queued; skipping.", run_id)
        return
    guard = _RunGuard(run_id, settings, session_factory)
    guard.start()
    try:
        _run_pipeline(
            run,
            settings,
            review_fn,
            session_factory,
            guard,
            upload_path,
            journey_email,
            journey_password,
            domain_token,
        )
    except RunAbandonedError:
        logger.info("Audit run %s was stopped elsewhere; late results dropped.", run_id)
    except RunTimedOutError:
        logger.warning("Audit run %s: stopped after its time limit.", run_id)
        _fail_run(session_factory, run_id, TIMEOUT_MESSAGE)
    except CodeInputError as exc:
        logger.info("Audit run %s failed: %s", run_id, exc)
        _fail_run(session_factory, run_id, str(exc))
    except ScanLimitError:
        logger.info("Audit run %s failed: the code is over the scan limits.", run_id)
        _fail_run(session_factory, run_id, TOO_LARGE_MESSAGE)
    except Exception:  # any pipeline failure fails the run safely
        logger.exception("Audit run %s failed.", run_id)
        message = TIMEOUT_MESSAGE if guard.expired() else GENERIC_FAILURE_MESSAGE
        _fail_run(session_factory, run_id, message)
    finally:
        guard.stop()
