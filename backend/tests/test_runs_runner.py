"""Audit-run pipeline tests against the old demo apps.

Demo loop targets (CONTRACT.md v2): the broken demo run lands risk 8.3,
verdict do_not_launch (planted secret 3.0, broken checkout 2.0, weak
password rule 1.0, missing security headers 1.0, insecure cookie 1.0,
debug mode 0.3); the fixed demo run lands risk 1.0, verdict launch
(CORS open to any origin only). Both apps are started as subprocesses
from ~/workspace/projects/launchaudit/demo-app/ using that project's own
venv, and killed afterwards.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models import Base
from app.repositories.audit_runs import AuditRunRepository
from app.repositories.findings import FindingRepository
from app.schemas.audit_run import (
    AuditRun,
    AuditRunStatus,
    JourneySkippedReason,
    LiveSkippedReason,
    Verdict,
)
from app.schemas.finding import (
    Confidence,
    Finding,
    FindingCategory,
    FindingEngine,
    FindingStatus,
    Severity,
)
from app.services.journeys.models import JourneyResult, JourneyStep, JourneyStepStatus
from app.services.live import LiveCheckResult
from app.services.report.report import build_report
from app.services.runs import execute_run
from app.services.runs import runner as runner_module
from app.services.runs.runner import TIMEOUT_MESSAGE, TOO_LARGE_MESSAGE
from app.services.scan import ScanLimitError, ScanOutcome

SettingsFactory = Callable[..., Settings]

DEMO_APP_DIR = Path.home() / "workspace" / "projects" / "launchaudit" / "demo-app"
# Code zips come from the demo apps committed in this repo, so the
# scan-only tests run anywhere (including CI). Only the live serving
# still needs the old out-of-repo apps and their venv.
REPO_DEMO_APP_DIR = Path(__file__).resolve().parents[2] / "demo-app"
DEMO_VENV_PYTHON = DEMO_APP_DIR / "venv" / "bin" / "python"
BROKEN_PORT = 8001
FIXED_PORT = 8002
STARTUP_TIMEOUT_SECONDS = 30.0

# Test-only password for the throwaway journey account; not a real secret.
TEST_PASSWORD = "TestPass123"  # noqa: S105


def _demo_apps_available() -> bool:
    return (
        DEMO_VENV_PYTHON.is_file()
        and (DEMO_APP_DIR / "broken" / "app.py").is_file()
        and (DEMO_APP_DIR / "fixed" / "app.py").is_file()
    )


def _wait_for_port(base_url: str, proc: subprocess.Popen, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Demo app at {base_url} exited early (code {proc.returncode}).")
        try:
            httpx.get(base_url, timeout=2, trust_env=False)
        except httpx.HTTPError:
            time.sleep(0.2)
        else:
            return
    raise RuntimeError(f"Demo app at {base_url} did not answer within {timeout}s.")


def _serve_demo_app(variant: str, port: int) -> Iterator[str]:
    """Start one demo app variant on its port; kill it when done."""
    if not _demo_apps_available():
        pytest.skip("Old demo apps not present at ~/workspace/projects/launchaudit/demo-app/")
    env = {**os.environ, "PORT": str(port)}
    proc = subprocess.Popen(  # noqa: S603 - fixed local command, no user input
        [str(DEMO_VENV_PYTHON), "app.py"],
        cwd=DEMO_APP_DIR / variant,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_port(base_url, proc, STARTUP_TIMEOUT_SECONDS)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture(scope="module")
def broken_app_url() -> Iterator[str]:
    """Serve the broken demo app on port 8001 for the module's tests."""
    yield from _serve_demo_app("broken", BROKEN_PORT)


@pytest.fixture(scope="module")
def fixed_app_url() -> Iterator[str]:
    """Serve the fixed demo app on port 8002 for the module's tests."""
    yield from _serve_demo_app("fixed", FIXED_PORT)


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[Callable[[], Session]]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'runs.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield maker
    engine.dispose()


@pytest.fixture
def run_settings(settings_factory: SettingsFactory, tmp_path: Path) -> Settings:
    return settings_factory(
        database_url=f"sqlite:///{tmp_path / 'runs.db'}",
        artifact_dir=tmp_path / "artifacts",
        allow_loopback_live_checks=True,
    )


def _create_run(session_factory: Callable[[], Session], **overrides: Any) -> AuditRun:
    values: dict[str, Any] = {
        "id": uuid4(),
        "project_name": "Demo app",
        "share_token": secrets.token_urlsafe(16),
    }
    values.update(overrides)
    run = AuditRun(**values)
    with session_factory() as session:
        created = AuditRunRepository(session).create(run)
        session.commit()
    return created


def _get_run(session_factory: Callable[[], Session], run_id: UUID) -> AuditRun | None:
    with session_factory() as session:
        return AuditRunRepository(session).get(run_id)


def _get_findings(session_factory: Callable[[], Session], run_id: UUID) -> list[Finding]:
    with session_factory() as session:
        return FindingRepository(session).list_for_run(run_id)


def _get_journey_steps(
    session_factory: Callable[[], Session], run_id: UUID
) -> list[dict[str, Any]] | None:
    with session_factory() as session:
        return AuditRunRepository(session).get_journey_steps(run_id)


def _zip_demo_tree(variant: str, dest: Path) -> Path:
    """Zip a demo app tree (code only, no runtime database or venv)."""
    source = REPO_DEMO_APP_DIR / variant
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if (
                not path.is_file()
                or path.suffix in {".db"}
                or "__pycache__" in path.parts
                or "venv" in path.parts
                or ".venv" in path.parts
            ):
                continue
            archive.write(path, path.relative_to(source))
    return dest


def _fresh_email() -> str:
    return f"audit-{uuid.uuid4().hex[:8]}@launchaudit.local"


# ------------------------------------------------------------- demo loop


def test_broken_demo_run(
    broken_app_url: str,
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
) -> None:
    zip_path = _zip_demo_tree("broken", tmp_path / "broken.zip")
    run = _create_run(session_factory, live_url=broken_app_url)

    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=zip_path,
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.progress == 100
    assert finished.verdict == Verdict.DO_NOT_LAUNCH
    assert finished.risk_score == 8.3
    assert finished.started_at is not None
    assert finished.finished_at is not None
    assert finished.error is None
    assert finished.domain_verified is True

    findings = _get_findings(session_factory, run.id)
    assert {finding.rule_id for finding in findings} == {
        "SECRET_KNOWN_PREFIX",
        "JOURNEY_STEP_FAILED",
        "WEAK_PASSWORD_RULE",
        "DEBUG_MODE",
        "MISSING_SECURITY_HEADERS",
        "INSECURE_COOKIE",
    }
    journey_finding = next(f for f in findings if f.rule_id == "JOURNEY_STEP_FAILED")
    assert journey_finding.severity.value == "high"
    assert journey_finding.evidence.screenshot_url == (
        f"/api/runs/{run.id}/artifacts/step-04-checkout.png"
    )

    steps = _get_journey_steps(session_factory, run.id)
    assert steps is not None
    assert [step["name"] for step in steps] == [
        "Sign up",
        "Log in",
        "Add to cart",
        "Check out",
    ]
    assert [step["status"] for step in steps] == [
        "passed",
        "passed",
        "passed",
        "failed",
    ]
    assert "payment" in (steps[3]["error"] or "").lower()
    assert (run_settings.artifact_dir / str(run.id) / "step-04-checkout.png").is_file()


def test_fixed_demo_run(
    fixed_app_url: str,
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
) -> None:
    zip_path = _zip_demo_tree("fixed", tmp_path / "fixed.zip")
    run = _create_run(session_factory, live_url=fixed_app_url)

    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=zip_path,
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.verdict == Verdict.LAUNCH
    assert finished.risk_score == 1.0
    assert finished.domain_verified is True

    findings = _get_findings(session_factory, run.id)
    # The code CORS finding is dropped: the live CORS finding wins.
    assert [(f.rule_id, f.engine.value) for f in findings] == [("CORS_OPEN", "live")]

    steps = _get_journey_steps(session_factory, run.id)
    assert steps is not None
    assert [step["status"] for step in steps] == ["passed"] * 4


def test_journey_skipped_without_credentials(
    broken_app_url: str,
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
) -> None:
    zip_path = _zip_demo_tree("broken", tmp_path / "broken.zip")
    run = _create_run(session_factory, live_url=broken_app_url)

    execute_run(run.id, run_settings, session_factory=session_factory, upload_path=zip_path)

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    # Code 4.3 + missing headers 1.0. The insecure cookie is only visible
    # on the login response, so without credentials it is not observed.
    assert finished.risk_score == 5.3
    assert finished.verdict == Verdict.DO_NOT_LAUNCH
    assert _get_journey_steps(session_factory, run.id) is None
    findings = _get_findings(session_factory, run.id)
    assert all(finding.engine.value != "journey" for finding in findings)
    assert {finding.rule_id for finding in findings if finding.engine.value == "live"} == {
        "MISSING_SECURITY_HEADERS"
    }


# ------------------------------------------------------------------- rerun


def test_rerun_marks_resolved_findings_fixed(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
) -> None:
    first = _create_run(session_factory)
    execute_run(
        first.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
    )
    first_finished = _get_run(session_factory, first.id)
    assert first_finished is not None
    assert first_finished.status == AuditRunStatus.SUCCEEDED
    assert first_finished.risk_score == 4.3
    assert first_finished.verdict == Verdict.FIX_FIRST

    second = _create_run(session_factory, previous_run_id=first.id)
    execute_run(
        second.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )
    second_finished = _get_run(session_factory, second.id)
    assert second_finished is not None
    assert second_finished.status == AuditRunStatus.SUCCEEDED
    # No live URL, so the code CORS finding survives (nothing to dedupe with).
    assert second_finished.risk_score == 1.0
    assert second_finished.verdict == Verdict.LAUNCH

    previous_findings = _get_findings(session_factory, first.id)
    assert len(previous_findings) == 3
    assert {finding.status for finding in previous_findings} == {FindingStatus.FIXED}


# ------------------------------------------------------- verification/skips


def test_unverified_domain_skips_live_checks(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
) -> None:
    # A public host with no domain token: live checks are skipped, never run.
    run = _create_run(session_factory, live_url="https://example.com")

    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.risk_score == 4.3
    assert finished.domain_verified is False
    findings = _get_findings(session_factory, run.id)
    assert all(finding.engine.value != "live" for finding in findings)


def test_unverified_domain_skips_journey(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
) -> None:
    # A public host with no domain token and journey credentials: the
    # journey is skipped too, so the server never signs up, logs in, or
    # clicks Pay on a site the submitter has not proven they own.
    run = _create_run(session_factory, live_url="https://example.com")

    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.risk_score == 4.3
    assert _get_journey_steps(session_factory, run.id) is None
    findings = _get_findings(session_factory, run.id)
    assert all(finding.engine.value != "journey" for finding in findings)


# ---------------------------------------------------------------- failures


def test_invalid_repo_url_fails_run_safely(
    session_factory: Callable[[], Session], run_settings: Settings
) -> None:
    run = _create_run(session_factory, repo_url="https://gitlab.com/example/shop")

    execute_run(run.id, run_settings, session_factory=session_factory)

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == "The repo URL must be an https GitHub URL."
    assert finished.progress == 5
    assert finished.finished_at is not None


def test_missing_upload_fails_run_safely(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    run = _create_run(session_factory)

    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=tmp_path / "gone.zip",
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == "The uploaded code is no longer available."
    assert finished.progress == 5


def test_bad_zip_fails_run_safely(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"this is not a zip file")
    run = _create_run(session_factory)

    execute_run(run.id, run_settings, session_factory=session_factory, upload_path=bad_zip)

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == "The uploaded zip file is not valid."


def test_zip_with_traversal_member_fails_run_safely(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as archive:
        archive.writestr("../evil.py", "x = 1\n")
    run = _create_run(session_factory)

    execute_run(run.id, run_settings, session_factory=session_factory, upload_path=evil_zip)

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == "The zip file contains unsafe paths."
    assert not (tmp_path / "evil.py").exists()


def test_missing_run_is_a_noop(
    session_factory: Callable[[], Session], run_settings: Settings
) -> None:
    execute_run(uuid4(), run_settings, session_factory=session_factory)


# --------------------------------------------------------------- ai review


def test_review_fn_is_called(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    seen: list[list[Finding]] = []

    def review(findings: list[Finding]) -> None:
        seen.append(list(findings))
        for finding in findings:
            finding.fix_guidance = "Reviewed."

    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        review,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
    )

    assert len(seen) == 1
    assert len(seen[0]) == 3
    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    findings = _get_findings(session_factory, run.id)
    assert all(finding.fix_guidance == "Reviewed." for finding in findings)


def test_review_fn_failure_does_not_fail_run(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    def failing_review(findings: list[Finding]) -> None:
        raise RuntimeError("AI is down")

    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        failing_review,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.risk_score == 4.3


def test_default_review_sets_ai_verdicts(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    # Regression: the orchestrator once called review_findings(findings)
    # without settings, so the real review raised TypeError and every run
    # silently shipped unreviewed findings. With no review_fn injected, the
    # rule-based fallback must still set an AI verdict on every finding.
    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    findings = _get_findings(session_factory, run.id)
    assert findings
    assert all(finding.ai_verdict is not None for finding in findings)


# ------------------------------------------------- coverage and verdicts


def _settings_with(settings_factory: SettingsFactory, tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": f"sqlite:///{tmp_path / 'runs.db'}",
        "artifact_dir": tmp_path / "artifacts",
        "allow_loopback_live_checks": True,
    }
    values.update(overrides)
    return settings_factory(**values)


def _code_finding(file: str, severity: Severity = Severity.CRITICAL) -> Finding:
    return Finding(
        id=uuid4(),
        rule_id="SECRET_KNOWN_PREFIX",
        engine=FindingEngine.NATIVE,
        category=FindingCategory.SECRETS,
        severity=severity,
        confidence=Confidence.LOW,
        title="Planted secret",
        file=file,
        start_line=1,
        end_line=1,
    )


def _stub_live(monkeypatch: pytest.MonkeyPatch, result: LiveCheckResult | Exception) -> None:
    def fake_live(*_args: Any, **_kwargs: Any) -> LiveCheckResult:
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(runner_module, "run_live_checks_detailed", fake_live)


def _stub_journey(monkeypatch: pytest.MonkeyPatch, result: JourneyResult | Exception) -> None:
    def fake_journey(*_args: Any, **_kwargs: Any) -> JourneyResult:
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(runner_module, "run_journey", fake_journey)


def test_coverage_without_live_url(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.code_checked is True
    assert finished.live_checked is False
    assert finished.live_skipped_reason == LiveSkippedReason.NO_LIVE_URL
    assert finished.journey_ran is False
    assert finished.journey_skipped_reason == JourneySkippedReason.NO_LIVE_URL
    # No live URL asked for: the verdict follows the score as before.
    assert finished.risk_score == 1.0
    assert finished.verdict == Verdict.LAUNCH
    report = build_report(finished, [], None, None, None)
    assert report.coverage_notes == []
    assert report.verdict_reason is None


def test_unverified_live_url_never_launches(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    # Low-risk code plus a live URL that cannot be verified: the score alone
    # says "launch", but the live site was never checked.
    run = _create_run(session_factory, live_url="https://example.com")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.risk_score == 1.0
    assert finished.verdict == Verdict.FIX_FIRST
    assert finished.code_checked is True
    assert finished.live_checked is False
    assert finished.live_skipped_reason == LiveSkippedReason.DOMAIN_NOT_VERIFIED
    assert finished.journey_ran is False
    assert finished.journey_skipped_reason == JourneySkippedReason.DOMAIN_NOT_VERIFIED

    report = build_report(finished, _get_findings(session_factory, run.id), None, None, None)
    assert "Live site not checked: domain not verified" in report.coverage_notes
    assert report.verdict_reason is not None
    assert "domain not verified" in report.verdict_reason
    assert report.run.live_skipped_reason == LiveSkippedReason.DOMAIN_NOT_VERIFIED


def test_unreachable_live_site_is_live_checks_failed(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_live(monkeypatch, LiveCheckResult(status="skipped", skipped_reason="unreachable"))
    run = _create_run(session_factory, live_url="http://127.0.0.1:9")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.domain_verified is True
    assert finished.live_checked is False
    assert finished.live_skipped_reason == LiveSkippedReason.LIVE_CHECKS_FAILED
    assert finished.journey_skipped_reason == JourneySkippedReason.NO_TEST_LOGIN
    assert finished.verdict == Verdict.FIX_FIRST


def test_live_check_crash_is_live_checks_failed(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_live(monkeypatch, RuntimeError("boom"))
    run = _create_run(session_factory, live_url="http://127.0.0.1:9")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.live_skipped_reason == LiveSkippedReason.LIVE_CHECKS_FAILED
    assert finished.verdict != Verdict.LAUNCH


def test_checked_live_site_and_journey_allow_launch(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_live(monkeypatch, LiveCheckResult(status="done"))
    _stub_journey(
        monkeypatch,
        JourneyResult(steps=[JourneyStep(name="Sign up", status=JourneyStepStatus.PASSED)]),
    )
    run = _create_run(session_factory, live_url="http://127.0.0.1:9")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.live_checked is True
    assert finished.live_skipped_reason is None
    assert finished.journey_ran is True
    assert finished.journey_skipped_reason is None
    assert finished.verdict == Verdict.LAUNCH
    report = build_report(finished, [], finished.journey_steps, None, None)
    assert report.coverage_notes == []
    assert report.verdict_reason is None


def test_journey_crash_is_journey_failed(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_live(monkeypatch, LiveCheckResult(status="done"))
    _stub_journey(monkeypatch, RuntimeError("browser died"))
    run = _create_run(session_factory, live_url="http://127.0.0.1:9")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.live_checked is True
    assert finished.journey_ran is False
    assert finished.journey_skipped_reason == JourneySkippedReason.JOURNEY_FAILED


def test_test_path_findings_are_reported_but_not_scored(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planted = [_code_finding("tests/test_app.py"), _code_finding("fixtures/leaky/app.py")]
    monkeypatch.setattr(
        runner_module, "run_code_scan", lambda _tree, **_kwargs: ScanOutcome(findings=list(planted))
    )
    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.risk_score == 0.0
    assert finished.verdict == Verdict.LAUNCH
    findings = _get_findings(session_factory, run.id)
    assert {f.file for f in findings} == {"tests/test_app.py", "fixtures/leaky/app.py"}
    assert build_report(finished, findings, None, None, None).excluded_from_score == 2


def test_scan_limit_error_has_user_facing_message(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def too_big(_tree: Path, **_kwargs: Any) -> ScanOutcome:
        raise ScanLimitError("Scanned tree exceeds 2000 files")

    monkeypatch.setattr(runner_module, "run_code_scan", too_big)
    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == TOO_LARGE_MESSAGE
    assert "too large" in finished.error
    assert "2000" not in finished.error


def test_real_scan_limit_is_user_facing(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.scan import runner as scan_runner

    monkeypatch.setattr(scan_runner, "MAX_TREE_FILES", 1)
    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("broken", tmp_path / "broken.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == TOO_LARGE_MESSAGE


# --------------------------------------------------- heartbeat and timeout


def test_progress_records_heartbeat(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )
    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.heartbeat_at is not None
    assert finished.started_at is not None
    assert finished.heartbeat_at >= finished.started_at


def _wait_until(condition: Callable[[], bool], timeout: float = 15.0) -> bool:
    """Poll a condition (bounded); never a fixed sleep the test depends on."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _heartbeat(session_factory: Callable[[], Session], run_id: UUID) -> datetime | None:
    current = _get_run(session_factory, run_id)
    assert current is not None
    return current.heartbeat_at


def test_heartbeat_ticks_during_a_long_stage(
    session_factory: Callable[[], Session],
    settings_factory: SettingsFactory,
    tmp_path: Path,
) -> None:
    settings = _settings_with(settings_factory, tmp_path, run_heartbeat_seconds=1)
    ticked: list[bool] = []

    def slow_review(findings: list[Finding]) -> None:
        # No progress update happens during this stage, so only the
        # heartbeat thread can move heartbeat_at forward.
        before = _heartbeat(session_factory, run.id)
        assert before is not None
        ticked.append(_wait_until(lambda: (_heartbeat(session_factory, run.id) or before) > before))

    run = _create_run(session_factory)
    execute_run(
        run.id,
        settings,
        slow_review,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    assert ticked == [True]
    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED


def test_guard_heartbeat_writes_and_detects_abandoned_run(
    session_factory: Callable[[], Session], run_settings: Settings
) -> None:
    old = datetime.now(UTC) - timedelta(minutes=5)
    run = _create_run(session_factory, status=AuditRunStatus.RUNNING, heartbeat_at=old)
    guard = runner_module._RunGuard(run.id, run_settings, session_factory)

    guard._beat()
    beat = _heartbeat(session_factory, run.id)
    assert beat is not None
    assert beat > old
    guard.check()  # still alive: no exception

    with session_factory() as session:
        AuditRunRepository(session).fail_if_active(
            run.id, error="Stale.", finished_at=datetime.now(UTC)
        )
        session.commit()
    guard._beat()
    with pytest.raises(runner_module.RunAbandonedError):
        guard.check()


def test_guard_thread_fails_run_at_deadline(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    monkeypatch.setattr(runner_module, "_clock", lambda: clock[0])
    run = _create_run(session_factory, status=AuditRunStatus.RUNNING)
    guard = runner_module._RunGuard(run.id, run_settings, session_factory)
    clock[0] = run_settings.run_timeout_seconds + 1.0

    guard.start()
    guard._thread.join(timeout=10)

    assert not guard._thread.is_alive()
    assert guard.expired()
    with pytest.raises(runner_module.RunTimedOutError):
        guard.check()
    failed = _get_run(session_factory, run.id)
    assert failed is not None
    assert failed.status == AuditRunStatus.FAILED
    assert failed.error == TIMEOUT_MESSAGE


def test_timeout_fails_run_and_drops_late_results(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A fake clock: the run passes its deadline while the AI review stage
    # is busy. The next checkpoint stops it and its findings are dropped.
    clock = [0.0]
    monkeypatch.setattr(runner_module, "_clock", lambda: clock[0])

    def slow_review(findings: list[Finding]) -> None:
        clock[0] = run_settings.run_timeout_seconds + 1.0

    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        slow_review,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == TIMEOUT_MESSAGE
    assert finished.verdict is None
    assert finished.progress == 85
    assert _get_findings(session_factory, run.id) == []


def test_run_failed_elsewhere_keeps_its_failure(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    # A stale check fails the run while the worker is still busy: the late
    # results are dropped and the failure stands.
    def failing_elsewhere(findings: list[Finding]) -> None:
        with session_factory() as session:
            AuditRunRepository(session).fail_if_active(
                run.id, error="Stopped elsewhere.", finished_at=datetime.now(UTC)
            )
            session.commit()

    run = _create_run(session_factory)
    execute_run(
        run.id,
        run_settings,
        failing_elsewhere,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == "Stopped elsewhere."
    assert _get_findings(session_factory, run.id) == []


def test_run_that_is_not_queued_is_not_started(
    session_factory: Callable[[], Session], run_settings: Settings, tmp_path: Path
) -> None:
    run = _create_run(session_factory, status=AuditRunStatus.FAILED, error="Swept.")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
    )
    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.FAILED
    assert finished.error == "Swept."
    assert finished.started_at is None


def test_journey_that_does_not_apply_is_no_shop_signup(
    session_factory: Callable[[], Session],
    run_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_live(monkeypatch, LiveCheckResult(status="done"))
    _stub_journey(
        monkeypatch,
        JourneyResult(
            steps=[JourneyStep(name="Sign up", status=JourneyStepStatus.SKIPPED)],
            skipped_reason="No /signup page.",
        ),
    )
    run = _create_run(session_factory, live_url="http://127.0.0.1:9")
    execute_run(
        run.id,
        run_settings,
        session_factory=session_factory,
        upload_path=_zip_demo_tree("fixed", tmp_path / "fixed.zip"),
        journey_email=_fresh_email(),
        journey_password=TEST_PASSWORD,
    )

    finished = _get_run(session_factory, run.id)
    assert finished is not None
    assert finished.status == AuditRunStatus.SUCCEEDED
    assert finished.journey_ran is False
    assert finished.journey_skipped_reason == JourneySkippedReason.NO_SHOP_SIGNUP
    # A shop journey that does not apply does not block launch.
    assert finished.verdict == Verdict.LAUNCH
    steps = _get_journey_steps(session_factory, run.id)
    assert steps is not None
    assert [step["status"] for step in steps] == ["skipped"]
    report = build_report(finished, [], steps, None, None)
    assert report.coverage_notes == ["User journey not run: the app has no shop sign-up page"]
