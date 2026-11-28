"""ENVIRONMENT=production: no public API docs, and a clean fail-fast startup.

The server path (`uvicorn app.main:create_app --factory`, as in start.sh)
must print one readable block naming every bad variable and exit non-zero,
never a traceback and never a configured value.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import BACKEND_DIR, Settings
from app.main import create_app

MakeClient = Callable[..., TestClient]

SESSION_SECRET = "session-s3cr3t-value-0123456789abcdef"  # noqa: S105 - test value
SHORT_SECRET = "short-s3cr3t-value"  # noqa: S105 - test value
DB_PASSWORD = "dbpass-s3cr3t-value"  # noqa: S105 - test value
PRODUCTION: dict[str, Any] = {
    "environment": "production",
    "session_secret": SESSION_SECRET,
    "frontend_url": "https://app.example.com",
    "cors_origins": ["https://app.example.com"],
}
DOC_PATHS = [
    "/api/docs",
    "/api/openapi.json",
    "/api/docs/oauth2-redirect",
    "/api/redoc",
    "/docs",
    "/redoc",
    "/openapi.json",
]
CONFIG_VARS = (
    "ENVIRONMENT",
    "DATABASE_URL",
    "SESSION_SECRET",
    "FRONTEND_URL",
    "CORS_ORIGINS",
    "API_AUTH_TOKEN",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REDIRECT_URI",
    "DEMO_LOGIN_ENABLED",
    "MAX_REQUEST_BYTES",
    "LOG_LEVEL",
)


@pytest.mark.parametrize("path", DOC_PATHS)
def test_production_serves_no_docs_or_schema(make_client: MakeClient, path: str) -> None:
    response = make_client(**PRODUCTION).get(path)

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "not_found", "message": "Resource not found."}}


def test_production_app_has_docs_disabled(settings_factory: Callable[..., Settings]) -> None:
    app = create_app(settings_factory(**PRODUCTION))

    assert app.openapi_url is None
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.swagger_ui_oauth2_redirect_url is None


@pytest.mark.parametrize("path", ["/api/docs", "/api/openapi.json", "/api/docs/oauth2-redirect"])
def test_development_serves_docs(make_client: MakeClient, path: str) -> None:
    assert make_client(environment="development").get(path).status_code == 200


# ------------------------------------------------------------- fail-fast startup


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in CONFIG_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_factory_without_settings_exits_with_one_block(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", f"postgres://app:{DB_PASSWORD}@db.internal/launchaudit")
    clean_env.setenv("SESSION_SECRET", SHORT_SECRET)

    with pytest.raises(SystemExit) as excinfo:
        create_app()

    err = capsys.readouterr().err
    assert excinfo.value.code == 1
    assert err.count("LaunchAudit cannot start in production") == 1
    for name in ("DATABASE_URL", "SESSION_SECRET", "FRONTEND_URL", "CORS_ORIGINS"):
        assert f"  - {name} (" in err
    assert "Traceback" not in err
    assert DB_PASSWORD not in err
    assert SHORT_SECRET not in err


def test_factory_without_settings_builds_from_a_valid_environment(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", "postgresql+psycopg://app@db.internal/launchaudit")
    clean_env.setenv("SESSION_SECRET", SESSION_SECRET)
    clean_env.setenv("FRONTEND_URL", "https://app.example.com")
    clean_env.setenv("CORS_ORIGINS", "https://app.example.com")

    app = create_app()

    assert app.state.settings.is_production
    assert app.openapi_url is None


def test_uvicorn_factory_start_prints_the_block_and_exits_non_zero() -> None:
    """The exact start.sh command, minus migrations, with a broken production env."""
    env = {key: value for key, value in os.environ.items() if key.upper() not in CONFIG_VARS}
    env.update(
        {
            "ENVIRONMENT": "production",
            "DATABASE_URL": f"postgresql://app:{DB_PASSWORD}@db.internal/launchaudit",
            "SESSION_SECRET": SHORT_SECRET,
            "FRONTEND_URL": "http://app.example.com",
            "CORS_ORIGINS": "*",
        }
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
        ],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert result.stderr.count("LaunchAudit cannot start in production.") == 1
    for name in ("DATABASE_URL", "SESSION_SECRET", "FRONTEND_URL", "CORS_ORIGINS"):
        assert f"  - {name} (" in result.stderr
    assert "Traceback" not in output
    assert DB_PASSWORD not in output
    assert SHORT_SECRET not in output
