"""Run reliability: startup sweep, stale-run detection and the migration."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings
from app.models import Base
from app.models.audit_run import AuditRunModel
from app.repositories.audit_runs import AuditRunRepository
from app.schemas.audit_run import AuditRun, AuditRunStatus, Verdict
from app.services.runs.maintenance import (
    INTERRUPTED_MESSAGE,
    STALE_MESSAGE,
    fail_if_stale,
    fail_stale_runs,
    run_startup_maintenance,
)
from app.services.runs.runner import TIMEOUT_MESSAGE

BACKEND_DIR = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
SessionFactory = Callable[[], Session]


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[SessionFactory]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'maintenance.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def settings(settings_factory: Callable[..., Settings]) -> Settings:
    return settings_factory(
        run_timeout_seconds=900, run_heartbeat_seconds=15, run_stale_after_seconds=180
    )


def _create(session_factory: SessionFactory, **overrides: Any) -> AuditRun:
    values: dict[str, Any] = {"id": uuid4(), "project_name": "Shop"}
    values.update(overrides)
    with session_factory() as session:
        created = AuditRunRepository(session).create(AuditRun(**values))
        session.commit()
    return created


def _get(session_factory: SessionFactory, run_id: UUID) -> AuditRun:
    with session_factory() as session:
        run = AuditRunRepository(session).get(run_id)
    assert run is not None
    return run


def _clear_heartbeat(session_factory: SessionFactory, run_id: UUID) -> None:
    """Simulate a row written before heartbeats existed."""
    with session_factory() as session:
        model = session.get(AuditRunModel, run_id)
        assert model is not None
        model.heartbeat_at = None
        session.commit()


# ------------------------------------------------------------ startup sweep


def test_startup_sweep_fails_leftover_runs(
    session_factory: SessionFactory, settings: Settings
) -> None:
    old = NOW - timedelta(minutes=10)
    queued = _create(session_factory, heartbeat_at=old)
    running = _create(
        session_factory, status=AuditRunStatus.RUNNING, started_at=old, heartbeat_at=old
    )
    legacy = _create(session_factory, status=AuditRunStatus.RUNNING, started_at=old)
    _clear_heartbeat(session_factory, legacy.id)
    never_seen = _create(session_factory)
    _clear_heartbeat(session_factory, never_seen.id)
    done = _create(
        session_factory,
        status=AuditRunStatus.SUCCEEDED,
        heartbeat_at=old,
        verdict=Verdict.LAUNCH,
        risk_score=0.0,
    )

    count = run_startup_maintenance(settings, session_factory=session_factory, now=NOW)

    assert count == 4
    for run_id in (queued.id, running.id, legacy.id, never_seen.id):
        swept = _get(session_factory, run_id)
        assert swept.status == AuditRunStatus.FAILED
        assert swept.error == INTERRUPTED_MESSAGE
        assert swept.finished_at is not None
    untouched = _get(session_factory, done.id)
    assert untouched.status == AuditRunStatus.SUCCEEDED
    assert untouched.error is None


def test_startup_sweep_spares_runs_alive_in_another_process(
    session_factory: SessionFactory, settings: Settings
) -> None:
    fresh = _create(
        session_factory,
        status=AuditRunStatus.RUNNING,
        started_at=NOW - timedelta(minutes=2),
        heartbeat_at=NOW - timedelta(seconds=5),
    )

    assert run_startup_maintenance(settings, session_factory=session_factory, now=NOW) == 0
    assert _get(session_factory, fresh.id).status == AuditRunStatus.RUNNING


def test_startup_sweep_never_raises(settings: Settings, tmp_path: Path) -> None:
    def broken_factory() -> Session:
        raise RuntimeError("database is down")

    assert run_startup_maintenance(settings, session_factory=broken_factory) == 0

    # A database without the tables (migrations not applied) is no error either.
    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    empty = sessionmaker(bind=engine)
    assert run_startup_maintenance(settings, session_factory=empty) == 0
    engine.dispose()


def test_startup_sweep_is_skipped_in_tests_without_a_factory(settings: Settings) -> None:
    assert settings.environment == "test"
    assert run_startup_maintenance(settings) == 0


# ---------------------------------------------------------- stale detection


def test_fail_if_stale_fails_silent_running_run(
    session_factory: SessionFactory, settings: Settings
) -> None:
    run = _create(
        session_factory,
        status=AuditRunStatus.RUNNING,
        started_at=NOW - timedelta(minutes=5),
        heartbeat_at=NOW - timedelta(minutes=4),
    )
    with session_factory() as session:
        result = fail_if_stale(session, run, settings, now=NOW)

    assert result.status == AuditRunStatus.FAILED
    assert result.error == STALE_MESSAGE
    assert _get(session_factory, run.id).status == AuditRunStatus.FAILED


def test_fail_if_stale_fails_queued_run_that_never_started(
    session_factory: SessionFactory, settings: Settings
) -> None:
    run = _create(session_factory, heartbeat_at=NOW - timedelta(minutes=4))
    with session_factory() as session:
        result = fail_if_stale(session, run, settings, now=NOW)
    assert result.status == AuditRunStatus.FAILED
    assert result.error == STALE_MESSAGE


def test_fail_if_stale_fails_run_over_its_time_limit(
    session_factory: SessionFactory, settings: Settings
) -> None:
    run = _create(
        session_factory,
        status=AuditRunStatus.RUNNING,
        started_at=NOW - timedelta(seconds=settings.run_timeout_seconds + 60),
        heartbeat_at=NOW - timedelta(seconds=5),
    )
    with session_factory() as session:
        result = fail_if_stale(session, run, settings, now=NOW)
    assert result.status == AuditRunStatus.FAILED
    assert result.error == TIMEOUT_MESSAGE


def test_fail_if_stale_leaves_live_and_finished_runs_alone(
    session_factory: SessionFactory, settings: Settings
) -> None:
    live = _create(
        session_factory,
        status=AuditRunStatus.RUNNING,
        started_at=NOW - timedelta(minutes=1),
        heartbeat_at=NOW - timedelta(seconds=10),
    )
    done = _create(
        session_factory,
        status=AuditRunStatus.SUCCEEDED,
        started_at=NOW - timedelta(hours=2),
        heartbeat_at=NOW - timedelta(hours=2),
    )
    with session_factory() as session:
        assert fail_if_stale(session, live, settings, now=NOW).status == AuditRunStatus.RUNNING
        assert fail_if_stale(session, done, settings, now=NOW).status == AuditRunStatus.SUCCEEDED
    assert _get(session_factory, live.id).status == AuditRunStatus.RUNNING
    assert _get(session_factory, done.id).status == AuditRunStatus.SUCCEEDED


def test_fail_if_stale_does_not_fail_a_run_that_just_heartbeated(
    session_factory: SessionFactory, settings: Settings
) -> None:
    # The caller read an old snapshot, but the worker heartbeated since:
    # the guarded update leaves the run running.
    snapshot = _create(
        session_factory,
        status=AuditRunStatus.RUNNING,
        started_at=NOW - timedelta(minutes=5),
        heartbeat_at=NOW - timedelta(minutes=4),
    )
    with session_factory() as session:
        AuditRunRepository(session).touch_heartbeat(snapshot.id, at=NOW)
        session.commit()
    with session_factory() as session:
        result = fail_if_stale(session, snapshot, settings, now=NOW)
    assert result.status == AuditRunStatus.RUNNING


def test_fail_stale_runs_maps_a_list(session_factory: SessionFactory, settings: Settings) -> None:
    stale = _create(
        session_factory,
        status=AuditRunStatus.RUNNING,
        started_at=datetime.now(UTC) - timedelta(minutes=5),
        heartbeat_at=datetime.now(UTC) - timedelta(minutes=4),
    )
    fresh = _create(session_factory)
    with session_factory() as session:
        results = fail_stale_runs(session, [stale, fresh], settings)
    assert [r.status for r in results] == [AuditRunStatus.FAILED, AuditRunStatus.QUEUED]


def test_new_run_starts_with_a_heartbeat(session_factory: SessionFactory) -> None:
    run = _create(session_factory)
    assert run.heartbeat_at is not None


# ---------------------------------------------------------------- migration


def test_migration_adds_and_drops_coverage_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "migrate.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("ENVIRONMENT", "test")
    from app.core.config import get_settings

    get_settings.cache_clear()
    # No ini file: alembic.ini would reconfigure logging for the whole session.
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    new_columns = {
        "heartbeat_at",
        "code_checked",
        "live_checked",
        "live_skipped_reason",
        "journey_ran",
        "journey_skipped_reason",
    }

    def columns() -> set[str]:
        engine = create_engine(f"sqlite:///{db_path}")
        try:
            return {c["name"] for c in inspect(engine).get_columns("audit_runs")}
        finally:
            engine.dispose()

    command.upgrade(config, "d1a0c0ffee01")
    assert not new_columns & columns()
    command.upgrade(config, "head")
    assert new_columns <= columns()
    command.downgrade(config, "d1a0c0ffee01")
    assert not new_columns & columns()
    command.downgrade(config, "base")
    get_settings.cache_clear()
