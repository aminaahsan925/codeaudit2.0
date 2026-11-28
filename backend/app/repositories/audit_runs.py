"""Audit run repository: the only code that reads/writes `audit_runs`.

Public methods take and return Pydantic schemas (`app.schemas.audit_run`);
ORM rows never leave this module. Writes are flushed, not committed: the
caller owns the transaction.

Lifecycle transitions that can race (start, finish, fail) are conditional
updates on the current status, so a run failed by a timeout or a stale
sweep is never flipped back to running or succeeded by a late worker.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CursorResult, func, or_, select, update

from app.models.audit_run import AuditRunModel
from app.repositories.base import BaseRepository
from app.schemas.audit_run import (
    AuditRun,
    AuditRunStatus,
    JourneySkippedReason,
    LiveSkippedReason,
    Verdict,
)

ACTIVE_STATUSES = (AuditRunStatus.QUEUED.value, AuditRunStatus.RUNNING.value)


def _ensure_aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; stored values are always UTC."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _model_to_schema(model: AuditRunModel) -> AuditRun:
    return AuditRun(
        id=model.id,
        project_name=model.project_name,
        repo_url=model.repo_url,
        live_url=model.live_url,
        status=AuditRunStatus(model.status),
        progress=model.progress,
        verdict=Verdict(model.verdict) if model.verdict is not None else None,
        risk_score=model.risk_score,
        started_at=_ensure_aware(model.started_at),
        finished_at=_ensure_aware(model.finished_at),
        error=model.error,
        share_token=model.share_token,
        is_guest=model.is_guest,
        journey_steps=model.journey_steps,
        previous_run_id=model.previous_run_id,
        domain_verified=model.domain_verified,
        heartbeat_at=_ensure_aware(model.heartbeat_at),
        code_checked=bool(model.code_checked),
        live_checked=bool(model.live_checked),
        live_skipped_reason=(
            LiveSkippedReason(model.live_skipped_reason)
            if model.live_skipped_reason is not None
            else None
        ),
        journey_ran=bool(model.journey_ran),
        journey_skipped_reason=(
            JourneySkippedReason(model.journey_skipped_reason)
            if model.journey_skipped_reason is not None
            else None
        ),
    )


def _schema_to_model(run: AuditRun, owner: str | None) -> AuditRunModel:
    return AuditRunModel(
        id=run.id,
        project_name=run.project_name,
        repo_url=str(run.repo_url) if run.repo_url is not None else None,
        live_url=str(run.live_url) if run.live_url is not None else None,
        status=run.status.value,
        progress=run.progress,
        verdict=run.verdict.value if run.verdict is not None else None,
        risk_score=run.risk_score,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error=run.error,
        share_token=run.share_token,
        is_guest=run.is_guest,
        journey_steps=run.journey_steps,
        previous_run_id=run.previous_run_id,
        domain_verified=run.domain_verified,
        # A new run is alive from the moment it is queued, so a run whose
        # worker never starts still goes stale instead of queuing forever.
        heartbeat_at=run.heartbeat_at or datetime.now(UTC),
        code_checked=run.code_checked,
        live_checked=run.live_checked,
        live_skipped_reason=(
            run.live_skipped_reason.value if run.live_skipped_reason is not None else None
        ),
        journey_ran=run.journey_ran,
        journey_skipped_reason=(
            run.journey_skipped_reason.value if run.journey_skipped_reason is not None else None
        ),
        owner=owner,
    )


def _last_seen() -> Any:
    """SQL expression: the run's last sign of life (heartbeat, else start)."""
    return func.coalesce(AuditRunModel.heartbeat_at, AuditRunModel.started_at)


class AuditRunRepository(BaseRepository[AuditRunModel]):
    """Create, read and update audit runs."""

    model = AuditRunModel

    def create(self, run: AuditRun, owner: str | None = None) -> AuditRun:
        """Persist a new run. `owner` is the owning user id, if any."""
        instance = self.add(_schema_to_model(run, owner))
        return _model_to_schema(instance)

    def get(self, run_id: UUID) -> AuditRun | None:  # type: ignore[override]
        model = super().get(run_id)
        return _model_to_schema(model) if model is not None else None

    def get_by_share_token(self, token: str) -> AuditRun | None:
        stmt = select(AuditRunModel).where(AuditRunModel.share_token == token)
        model = self.session.scalars(stmt).first()
        return _model_to_schema(model) if model is not None else None

    def list_by_owner(self, owner: str, *, limit: int = 50) -> list[AuditRun]:
        """Runs owned by `owner`, newest first (by start time).

        Runs that never started have no start time and sort last.
        """
        limit = max(1, min(limit, 500))
        stmt = (
            select(AuditRunModel)
            .where(AuditRunModel.owner == owner)
            .order_by(AuditRunModel.started_at.desc().nulls_last())
            .limit(limit)
        )
        return [_model_to_schema(model) for model in self.session.scalars(stmt).all()]

    def get_journey_steps(self, run_id: UUID) -> list[dict[str, Any]] | None:
        """The journey steps stored for a run, or None when no journey ran.

        Journey steps are JSON on the row, not (yet) a field of the AuditRun
        schema, so they round-trip through this reader and
        `update_journey_steps` instead of `_model_to_schema`.
        """
        model = super().get(run_id)
        if model is None:
            return None
        return model.journey_steps

    def update_journey_steps(self, run_id: UUID, steps: list[dict[str, Any]]) -> AuditRun | None:
        """Store the journey step list for a run. Returns None when missing."""
        model = super().get(run_id)
        if model is None:
            return None
        model.journey_steps = steps
        self.session.flush()
        return _model_to_schema(model)

    def update_domain_verified(self, run_id: UUID, *, verified: bool = True) -> AuditRun | None:
        """Record whether the run's live domain passed verification."""
        model = super().get(run_id)
        if model is None:
            return None
        model.domain_verified = verified
        self.session.flush()
        return _model_to_schema(model)

    def update_status(
        self,
        run_id: UUID,
        *,
        status: AuditRunStatus | None = None,
        progress: int | None = None,
        error: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        heartbeat_at: datetime | None = None,
    ) -> AuditRun | None:
        """Update lifecycle fields; fields left as None are untouched.

        Returns None when no run has this id.
        """
        model = super().get(run_id)
        if model is None:
            return None
        if status is not None:
            model.status = status.value
        if progress is not None:
            model.progress = progress
        if error is not None:
            model.error = error
        if started_at is not None:
            model.started_at = started_at
        if finished_at is not None:
            model.finished_at = finished_at
        if heartbeat_at is not None:
            model.heartbeat_at = heartbeat_at
        self.session.flush()
        return _model_to_schema(model)

    def update_result(
        self, run_id: UUID, *, verdict: Verdict, risk_score: float
    ) -> AuditRun | None:
        """Store the finished run's verdict and risk score."""
        model = super().get(run_id)
        if model is None:
            return None
        model.verdict = verdict.value
        model.risk_score = risk_score
        self.session.flush()
        return _model_to_schema(model)

    # ------------------------------------------------- guarded transitions

    def _execute_update(self, stmt: Any) -> int:
        result = self.session.execute(stmt.execution_options(synchronize_session=False))
        self.session.flush()
        return result.rowcount if isinstance(result, CursorResult) else 0

    def start_run(self, run_id: UUID, *, started_at: datetime, progress: int) -> bool:
        """Move a queued run to running. False when it is no longer queued."""
        stmt = (
            update(AuditRunModel)
            .where(
                AuditRunModel.id == run_id,
                AuditRunModel.status == AuditRunStatus.QUEUED.value,
            )
            .values(
                status=AuditRunStatus.RUNNING.value,
                progress=progress,
                started_at=started_at,
                heartbeat_at=started_at,
            )
        )
        return self._execute_update(stmt) == 1

    def record_progress(self, run_id: UUID, *, progress: int, at: datetime) -> bool:
        """Store progress and a heartbeat on a running run only."""
        stmt = (
            update(AuditRunModel)
            .where(
                AuditRunModel.id == run_id,
                AuditRunModel.status == AuditRunStatus.RUNNING.value,
            )
            .values(progress=progress, heartbeat_at=at)
        )
        return self._execute_update(stmt) == 1

    def touch_heartbeat(self, run_id: UUID, *, at: datetime) -> bool:
        """Record a heartbeat on an active run. False when it is not active."""
        stmt = (
            update(AuditRunModel)
            .where(AuditRunModel.id == run_id, AuditRunModel.status.in_(ACTIVE_STATUSES))
            .values(heartbeat_at=at)
        )
        return self._execute_update(stmt) == 1

    def complete_run(
        self,
        run_id: UUID,
        *,
        verdict: Verdict,
        risk_score: float,
        finished_at: datetime,
        code_checked: bool,
        live_checked: bool,
        live_skipped_reason: LiveSkippedReason | None,
        journey_ran: bool,
        journey_skipped_reason: JourneySkippedReason | None,
    ) -> bool:
        """Mark a running run succeeded with its result and coverage.

        False (and nothing written) when the run is no longer running, e.g.
        it was already failed by a timeout or a stale sweep.
        """
        stmt = (
            update(AuditRunModel)
            .where(
                AuditRunModel.id == run_id,
                AuditRunModel.status == AuditRunStatus.RUNNING.value,
            )
            .values(
                status=AuditRunStatus.SUCCEEDED.value,
                progress=100,
                finished_at=finished_at,
                heartbeat_at=finished_at,
                verdict=verdict.value,
                risk_score=round(risk_score, 1),
                code_checked=code_checked,
                live_checked=live_checked,
                live_skipped_reason=(
                    live_skipped_reason.value if live_skipped_reason is not None else None
                ),
                journey_ran=journey_ran,
                journey_skipped_reason=(
                    journey_skipped_reason.value if journey_skipped_reason is not None else None
                ),
            )
        )
        return self._execute_update(stmt) == 1

    def fail_if_active(
        self,
        run_id: UUID,
        *,
        error: str,
        finished_at: datetime,
        last_seen_before: datetime | None = None,
        started_before: datetime | None = None,
    ) -> bool:
        """Fail a queued or running run. False when it is not active.

        With `last_seen_before`, only a run whose last heartbeat (or start)
        is older than that instant is failed; with `started_before`, only a
        run started before it. Given both, either condition is enough.
        """
        stmt = update(AuditRunModel).where(
            AuditRunModel.id == run_id, AuditRunModel.status.in_(ACTIVE_STATUSES)
        )
        conditions = []
        if last_seen_before is not None:
            conditions.append(_last_seen() < last_seen_before)
        if started_before is not None:
            conditions.append(AuditRunModel.started_at < started_before)
        if conditions:
            stmt = stmt.where(or_(*conditions))
        stmt = stmt.values(status=AuditRunStatus.FAILED.value, error=error, finished_at=finished_at)
        return self._execute_update(stmt) == 1

    def fail_active_runs(
        self,
        *,
        error: str,
        finished_at: datetime,
        last_seen_before: datetime | None = None,
    ) -> int:
        """Fail every queued or running run; returns how many were failed.

        With `last_seen_before`, runs that showed life at or after that
        instant are spared; a run with no heartbeat and no start time counts
        as long dead.
        """
        stmt = update(AuditRunModel).where(AuditRunModel.status.in_(ACTIVE_STATUSES))
        if last_seen_before is not None:
            stmt = stmt.where(or_(_last_seen().is_(None), _last_seen() < last_seen_before))
        stmt = stmt.values(status=AuditRunStatus.FAILED.value, error=error, finished_at=finished_at)
        return self._execute_update(stmt)

    def reload(self, run_id: UUID) -> AuditRun | None:
        """Re-read a run after a guarded update (bypasses the identity map)."""
        model = self.session.get(AuditRunModel, run_id, populate_existing=True)
        return _model_to_schema(model) if model is not None else None
