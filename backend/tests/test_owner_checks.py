"""Owner checks on runs, reports, PDFs, artifacts and reruns.

An owned run (owner recorded) is visible only to its owner: everyone else,
signed in or not, gets the same 404 as a missing run, so existence never
leaks. Guest runs stay readable by id. A share token opens the shared
report, the PDF and journey screenshots for anyone, and is never echoed
back on the shared endpoint or shown to non-owners.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.routers import runs as runs_router
from app.core.config import Settings
from app.core.ratelimit import reset as reset_rate_limits
from app.core.security import issue_session_token
from app.db import get_db
from app.main import create_app
from app.models import Base
from app.repositories.audit_runs import AuditRunRepository
from app.repositories.run_owners import RunOwnerRepository
from app.schemas.audit_run import AuditRun, AuditRunStatus

SettingsFactory = Callable[..., Settings]

TEST_SESSION_SECRET = "test-session-secret-0123456789abcdef0123456789"  # noqa: S105
OWNER_ID = UUID("11111111-1111-4111-8111-111111111111")
OTHER_ID = UUID("22222222-2222-4222-8222-222222222222")
# The owner key stored on runs is the principal subject: the user id.
OWNER_KEY = str(OWNER_ID)
OWNER_SHARE_TOKEN = "owner-share-token-0123456789"  # noqa: S105 - test value
GUEST_SHARE_TOKEN = "guest-share-token-0123456789"  # noqa: S105 - test value
SCREENSHOT = "step-01-signup.png"


def _bearer(user_id: UUID, email: str) -> dict[str, str]:
    token = issue_session_token(
        TEST_SESSION_SECRET,
        user_id=user_id,
        email=email,
        name=None,
        picture_url=None,
        demo=False,
    )
    return {"Authorization": f"Bearer {token}"}


OWNER = _bearer(OWNER_ID, "owner@example.com")
OTHER = _bearer(OTHER_ID, "other@example.com")


@pytest.fixture
def db_session(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with maker() as session:
        reset_rate_limits(session)
        yield session
    engine.dispose()


@pytest.fixture
def run_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_execute_run(run_id: UUID, settings: Settings, review_fn: object = None, **kw: Any):
        calls.append({"run_id": run_id, **kw})

    monkeypatch.setattr(runs_router, "execute_run", fake_execute_run)
    return calls


@pytest.fixture
def client(
    settings_factory: SettingsFactory,
    db_session: Session,
    tmp_path: Path,
    run_calls: list[dict[str, Any]],
) -> TestClient:
    settings = settings_factory(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        artifact_dir=tmp_path / "artifacts",
        session_secret=TEST_SESSION_SECRET,
    )
    app = create_app(settings)
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app, raise_server_exceptions=False)


def _make_run(db_session: Session, *, owner: str | None, share_token: str) -> AuditRun:
    run = AuditRunRepository(db_session).create(
        AuditRun(
            id=uuid4(),
            project_name="Shop",
            repo_url="https://github.com/example/shop",
            status=AuditRunStatus.SUCCEEDED,
            share_token=share_token,
            is_guest=owner is None,
        ),
        owner=owner,
    )
    db_session.commit()
    return run


@pytest.fixture
def owned_run(db_session: Session) -> AuditRun:
    return _make_run(db_session, owner=OWNER_KEY, share_token=OWNER_SHARE_TOKEN)


@pytest.fixture
def guest_run(db_session: Session) -> AuditRun:
    return _make_run(db_session, owner=None, share_token=GUEST_SHARE_TOKEN)


def _screenshot(tmp_path: Path, run: AuditRun) -> None:
    run_dir = tmp_path / "artifacts" / str(run.id)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / SCREENSHOT).write_bytes(b"\x89PNG fake")


def _assert_not_found(response: Any) -> None:
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# --------------------------------------------------------------- owner ok


def test_owner_reads_run_report_pdf_and_artifact(
    client: TestClient, owned_run: AuditRun, tmp_path: Path
) -> None:
    _screenshot(tmp_path, owned_run)
    run_id = owned_run.id

    run = client.get(f"/api/runs/{run_id}", headers=OWNER)
    assert run.status_code == 200
    assert run.json()["share_token"] == OWNER_SHARE_TOKEN

    report = client.get(f"/api/runs/{run_id}/report", headers=OWNER)
    assert report.status_code == 200
    assert report.json()["run"]["share_token"] == OWNER_SHARE_TOKEN

    pdf = client.get(f"/api/runs/{run_id}/report.pdf", headers=OWNER)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    art = client.get(f"/api/runs/{run_id}/artifacts/{SCREENSHOT}", headers=OWNER)
    assert art.status_code == 200
    assert art.headers["content-type"] == "image/png"


# ----------------------------------------------------- cross-user is 404


@pytest.mark.parametrize("headers", [OTHER, {}], ids=["other-user", "anonymous"])
def test_non_owner_gets_404_everywhere(
    client: TestClient,
    owned_run: AuditRun,
    tmp_path: Path,
    run_calls: list[dict[str, Any]],
    headers: dict[str, str],
) -> None:
    _screenshot(tmp_path, owned_run)
    run_id = owned_run.id

    _assert_not_found(client.get(f"/api/runs/{run_id}", headers=headers))
    _assert_not_found(client.get(f"/api/runs/{run_id}/report", headers=headers))
    _assert_not_found(client.get(f"/api/runs/{run_id}/report.pdf", headers=headers))
    _assert_not_found(client.get(f"/api/runs/{run_id}/artifacts/{SCREENSHOT}", headers=headers))
    _assert_not_found(client.post(f"/api/runs/{run_id}/rerun", json={}, headers=headers))
    assert run_calls == []


def test_non_owner_404_matches_missing_run(client: TestClient, owned_run: AuditRun) -> None:
    hidden = client.get(f"/api/runs/{owned_run.id}", headers=OTHER)
    missing = client.get(f"/api/runs/{uuid4()}", headers=OTHER)
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()


def test_wrong_share_token_does_not_open_owned_pdf_or_artifact(
    client: TestClient, owned_run: AuditRun, tmp_path: Path
) -> None:
    _screenshot(tmp_path, owned_run)
    run_id = owned_run.id
    _assert_not_found(client.get(f"/api/runs/{run_id}/report.pdf?token=wrong"))
    _assert_not_found(client.get(f"/api/runs/{run_id}/artifacts/{SCREENSHOT}?token=wrong"))
    # Another run's valid token is still the wrong token.
    _assert_not_found(
        client.get(f"/api/runs/{run_id}/report.pdf?token={GUEST_SHARE_TOKEN}"),
    )


def test_dev_bearer_stub_does_not_open_a_users_run(
    client: TestClient, owned_run: AuditRun, api_token: str
) -> None:
    stub = {"Authorization": f"Bearer {api_token}"}
    _assert_not_found(client.get(f"/api/runs/{owned_run.id}", headers=stub))
    _assert_not_found(client.get(f"/api/runs/{owned_run.id}/report.pdf", headers=stub))


# ------------------------------------------------------- share token ok


def test_share_token_opens_shared_report_pdf_and_artifact(
    client: TestClient, owned_run: AuditRun, tmp_path: Path
) -> None:
    _screenshot(tmp_path, owned_run)
    run_id = owned_run.id

    shared = client.get(f"/api/reports/shared/{OWNER_SHARE_TOKEN}", headers=OTHER)
    assert shared.status_code == 200
    assert shared.json()["run"]["id"] == str(run_id)

    pdf = client.get(f"/api/runs/{run_id}/report.pdf?token={OWNER_SHARE_TOKEN}")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    art = client.get(f"/api/runs/{run_id}/artifacts/{SCREENSHOT}?token={OWNER_SHARE_TOKEN}")
    assert art.status_code == 200


def test_share_token_never_returned_on_shared_endpoint(
    client: TestClient, owned_run: AuditRun, guest_run: AuditRun
) -> None:
    for token in (OWNER_SHARE_TOKEN, GUEST_SHARE_TOKEN):
        response = client.get(f"/api/reports/shared/{token}")
        assert response.status_code == 200
        assert response.json()["run"]["share_token"] is None
        assert token not in response.text


def test_share_token_does_not_open_run_json_or_rerun(
    client: TestClient, owned_run: AuditRun
) -> None:
    run_id = owned_run.id
    _assert_not_found(client.get(f"/api/runs/{run_id}?token={OWNER_SHARE_TOKEN}"))
    _assert_not_found(client.post(f"/api/runs/{run_id}/rerun?token={OWNER_SHARE_TOKEN}", json={}))


# ------------------------------------------------------------ guest runs


def test_guest_run_is_readable_by_id(client: TestClient, guest_run: AuditRun) -> None:
    run = client.get(f"/api/runs/{guest_run.id}", headers=OTHER)
    assert run.status_code == 200
    # The id holder of a guest run is its creator, so they get the token.
    assert run.json()["share_token"] == GUEST_SHARE_TOKEN
    assert client.get(f"/api/runs/{guest_run.id}/report").status_code == 200


def test_signed_in_rerun_of_guest_run_stays_guest(
    client: TestClient, guest_run: AuditRun, db_session: Session
) -> None:
    response = client.post(f"/api/runs/{guest_run.id}/rerun", json={}, headers=OTHER)
    assert response.status_code == 201
    body = response.json()
    assert body["is_guest"] is True
    assert body["previous_run_id"] == str(guest_run.id)
    assert RunOwnerRepository(db_session).get_owner(UUID(body["id"])) is None


# ----------------------------------------------------------------- rerun


def test_rerun_keeps_original_owner(
    client: TestClient, owned_run: AuditRun, db_session: Session
) -> None:
    response = client.post(f"/api/runs/{owned_run.id}/rerun", json={}, headers=OWNER)
    assert response.status_code == 201
    body = response.json()
    assert body["is_guest"] is False
    assert body["share_token"]
    assert body["share_token"] != OWNER_SHARE_TOKEN
    assert RunOwnerRepository(db_session).get_owner(UUID(body["id"])) == OWNER_KEY
    # The rerun is the owner's: listed for them, hidden from others.
    listed = client.get("/api/runs", headers=OWNER).json()
    assert body["id"] in {run["id"] for run in listed}
    _assert_not_found(client.get(f"/api/runs/{body['id']}", headers=OTHER))


def test_list_runs_never_shows_another_users_runs(client: TestClient, owned_run: AuditRun) -> None:
    response = client.get("/api/runs", headers=OTHER)
    assert response.status_code == 200
    assert response.json() == []


# ------------------------------------------------------------- artifacts


def test_missing_screenshot_is_friendly_404(client: TestClient, owned_run: AuditRun) -> None:
    response = client.get(f"/api/runs/{owned_run.id}/artifacts/{SCREENSHOT}", headers=OWNER)
    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "artifact_missing",
            "message": "This screenshot is no longer available.",
        }
    }


def test_missing_screenshot_for_non_owner_is_plain_404(
    client: TestClient, owned_run: AuditRun
) -> None:
    # A non-owner must not learn whether a screenshot was ever recorded.
    _assert_not_found(client.get(f"/api/runs/{owned_run.id}/artifacts/{SCREENSHOT}"))


def test_non_screenshot_name_is_plain_404(
    client: TestClient, guest_run: AuditRun, tmp_path: Path
) -> None:
    run_dir = tmp_path / "artifacts" / str(guest_run.id)
    run_dir.mkdir(parents=True)
    (run_dir / "upload.zip").write_bytes(b"PK zip")
    _assert_not_found(client.get(f"/api/runs/{guest_run.id}/artifacts/upload.zip"))


def test_legacy_email_owner_does_not_match_by_email(
    client: TestClient, db_session: Session
) -> None:
    # Owners are matched by user id only, never by email (emails can change
    # and demo addresses are reused).
    run = _make_run(db_session, owner="owner@example.com", share_token="legacy-token-0123")  # noqa: S106
    _assert_not_found(client.get(f"/api/runs/{run.id}", headers=OWNER))


# ------------------------------------------------------------ stale runs


def _stale_running_run(db_session: Session, *, owner: str | None, share_token: str) -> AuditRun:
    long_ago = datetime.now(UTC) - timedelta(days=1)
    run = AuditRunRepository(db_session).create(
        AuditRun(
            id=uuid4(),
            project_name="Stuck shop",
            repo_url="https://github.com/example/shop",
            status=AuditRunStatus.RUNNING,
            started_at=long_ago,
            heartbeat_at=long_ago,
            share_token=share_token,
            is_guest=owner is None,
        ),
        owner=owner,
    )
    db_session.commit()
    return run


def test_stale_run_reads_as_failed_for_owner_only(client: TestClient, db_session: Session) -> None:
    run = _stale_running_run(db_session, owner=OWNER_KEY, share_token="stale-token-0123456789")  # noqa: S106

    # A non-owner learns nothing and changes nothing.
    _assert_not_found(client.get(f"/api/runs/{run.id}", headers=OTHER))
    stored = AuditRunRepository(db_session).reload(run.id)
    assert stored is not None
    assert stored.status == AuditRunStatus.RUNNING

    body = client.get(f"/api/runs/{run.id}", headers=OWNER).json()
    assert body["status"] == "failed"
    assert body["error"]
    listed = client.get("/api/runs", headers=OWNER).json()
    assert [item["status"] for item in listed] == ["failed"]


def test_shared_report_of_stale_run_is_failed_and_only_hides_share_token(
    client: TestClient, db_session: Session
) -> None:
    token = "stale-shared-token-0123456789"  # noqa: S105 - test value
    run = _stale_running_run(db_session, owner=OWNER_KEY, share_token=token)

    shared = client.get(f"/api/reports/shared/{token}").json()["run"]
    owner_view = client.get(f"/api/runs/{run.id}/report", headers=OWNER).json()["run"]

    assert shared["status"] == "failed"
    assert shared["share_token"] is None
    assert owner_view["share_token"] == token
    # Everything else (coverage, heartbeat, skip reasons) is the same.
    differing = {key for key in owner_view if owner_view[key] != shared[key]}
    assert differing == {"share_token"}
