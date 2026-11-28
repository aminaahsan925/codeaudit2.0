from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import (
    BACKEND_DIR,
    MIN_API_AUTH_TOKEN_LENGTH,
    Settings,
    SettingsError,
    get_settings,
    validate_startup_config,
)
from app.core.config import main as config_main

DB_SECRET = "dbpass-s3cr3t-value"  # noqa: S105
TOKEN_SECRET = "api-token-s3cr3t-value-0123456789abcdef"  # noqa: S105
SHORT_TOKEN_SECRET = "short-s3cr3t-token"  # noqa: S105
VALID_DB_URL = f"postgresql+psycopg://app:{DB_SECRET}@db.internal:5432/launchaudit"
SESSION_SECRET = "session-s3cr3t-value-0123456789abcdef"  # noqa: S105

MakeClient = Callable[..., TestClient]
SettingsFactory = Callable[..., Settings]


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Isolate env loading: no backend/.env, no relevant variables, ENVIRONMENT=test.

    Tests set what they need through the returned monkeypatch, so every change
    is undone after the test.
    """
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in (
        "DATABASE_URL",
        "ENVIRONMENT",
        "CORS_ORIGINS",
        "API_AUTH_TOKEN",
        "MAX_REQUEST_BYTES",
        "LOG_LEVEL",
        "APP_VERSION",
        "ARTIFACT_DIR",
        "ALLOW_LOOPBACK_LIVE_CHECKS",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "AUDIT_RATE_LIMIT_PER_HOUR",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_REDIRECT_URI",
        "SESSION_SECRET",
        "FRONTEND_URL",
        "ARTIFACTS_DIR",
        "DEMO_LOGIN_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENVIRONMENT", "test")
    return monkeypatch


def test_missing_database_url_fails_fast_naming_the_variable(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("API_AUTH_TOKEN", TOKEN_SECRET)

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    assert "DATABASE_URL" in str(excinfo.value)
    assert TOKEN_SECRET not in str(excinfo.value)


def test_missing_database_url_error_has_no_chained_input(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("API_AUTH_TOKEN", TOKEN_SECRET)

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    assert excinfo.value.__cause__ is None
    assert TOKEN_SECRET not in repr(excinfo.value)


def test_wrong_database_scheme_does_not_leak_the_url(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", f"postgresql://app:{DB_SECRET}@db.internal/launchaudit")

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert "DATABASE_URL" in message
    assert DB_SECRET not in message
    assert "db.internal" not in message


def test_invalid_values_name_variable_but_not_value(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("MAX_REQUEST_BYTES", "not-a-number-xyz")
    clean_env.setenv("LOG_LEVEL", "LOUDEST")

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert "MAX_REQUEST_BYTES" in message
    assert "LOG_LEVEL" in message
    assert "not-a-number-xyz" not in message
    assert "LOUDEST" not in message
    assert DB_SECRET not in message


def test_non_positive_request_limit_is_rejected(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("MAX_REQUEST_BYTES", "0")

    with pytest.raises(SettingsError, match="MAX_REQUEST_BYTES"):
        get_settings()


def test_wildcard_cors_rejected_in_production(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("CORS_ORIGINS", "*")

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert "CORS_ORIGINS" in message
    assert DB_SECRET not in message


def test_wildcard_among_other_origins_rejected_in_production(
    settings_factory: SettingsFactory,
) -> None:
    with pytest.raises(ValidationError):
        settings_factory(environment="production", cors_origins="https://a.example.com,*")


def test_wildcard_cors_is_not_rejected_outside_production(
    settings_factory: SettingsFactory,
) -> None:
    assert settings_factory(environment="development", cors_origins="*").cors_origins == ["*"]


def test_cors_origins_accepts_comma_separated(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("CORS_ORIGINS", "https://a.example.com, https://b.example.com ,,")

    assert get_settings().cors_origins == ["https://a.example.com", "https://b.example.com"]


def test_cors_origins_accepts_json_array(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("CORS_ORIGINS", '["https://a.example.com","https://b.example.com"]')

    assert get_settings().cors_origins == ["https://a.example.com", "https://b.example.com"]


def test_cors_origins_default(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)

    assert get_settings().cors_origins == [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


def test_defaults(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", "development")

    settings = get_settings()

    assert settings.environment == "development"
    assert settings.max_request_bytes == 10_485_760
    assert settings.api_auth_token is None
    assert settings.log_level == "INFO"
    assert settings.is_production is False
    assert settings.artifact_dir == BACKEND_DIR / "artifacts"
    assert settings.allow_loopback_live_checks is False
    assert settings.gemini_api_key is None
    assert settings.groq_api_key is None
    assert settings.audit_rate_limit_per_hour == 10


def test_environment_and_log_level_are_normalised(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", " Production ")
    clean_env.setenv("CORS_ORIGINS", "https://app.example.com")
    clean_env.setenv("FRONTEND_URL", "https://app.example.com")
    clean_env.setenv("SESSION_SECRET", SESSION_SECRET)
    clean_env.setenv("LOG_LEVEL", "debug")

    settings = get_settings()

    assert settings.is_production is True
    assert settings.log_level == "DEBUG"


def test_empty_api_token_is_unset(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("API_AUTH_TOKEN", "")

    assert get_settings().api_auth_token is None


def test_secrets_are_hidden_in_repr(settings_factory: SettingsFactory) -> None:
    settings = settings_factory(database_url=VALID_DB_URL, api_auth_token=TOKEN_SECRET)

    assert DB_SECRET not in repr(settings)
    assert TOKEN_SECRET not in repr(settings)
    assert DB_SECRET not in str(settings)
    assert TOKEN_SECRET not in str(settings)


def test_settings_are_cached(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)

    assert get_settings() is get_settings()


@pytest.mark.parametrize("path", ["/api/docs", "/api/openapi.json"])
def test_production_disables_docs_and_schema(make_client: MakeClient, path: str) -> None:
    client = make_client(
        environment="production",
        cors_origins=["https://app.example.com"],
        frontend_url="https://app.example.com",
        session_secret="test-session-secret-for-production-tests",  # noqa: S106 - test value
    )

    response = client.get(path)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("path", ["/api/docs", "/api/openapi.json"])
def test_development_serves_docs_and_schema(make_client: MakeClient, path: str) -> None:
    assert make_client(environment="development").get(path).status_code == 200


def test_production_app_still_serves_the_api(make_client: MakeClient) -> None:
    client = make_client(
        environment="production",
        cors_origins=["https://app.example.com"],
        frontend_url="https://app.example.com",
        session_secret="test-session-secret-for-production-tests",  # noqa: S106 - test value
    )

    assert client.get("/api/health").status_code == 200


def test_production_cors_only_allows_configured_origins(make_client: MakeClient) -> None:
    client = make_client(
        environment="production",
        cors_origins=["https://app.example.com"],
        frontend_url="https://app.example.com",
        session_secret="test-session-secret-for-production-tests",  # noqa: S106 - test value
    )

    allowed = client.get("/api/health", headers={"Origin": "https://app.example.com"})
    other = client.get("/api/health", headers={"Origin": "https://evil.example.com"})

    assert allowed.headers["access-control-allow-origin"] == "https://app.example.com"
    assert "access-control-allow-origin" not in other.headers


def test_error_responses_never_contain_configured_secrets(
    settings_factory: SettingsFactory,
) -> None:
    from app.main import create_app

    settings = settings_factory(database_url=VALID_DB_URL, api_auth_token=TOKEN_SECRET)
    client = TestClient(create_app(settings))

    responses = [
        client.get("/api/auth/me"),
        client.get("/api/auth/me", headers={"Authorization": "Bearer nope"}),
        client.get("/api/missing"),
        client.post("/api/health"),
    ]

    for response in responses:
        assert DB_SECRET not in response.text
        assert TOKEN_SECRET not in response.text
        assert TOKEN_SECRET not in str(response.headers)


def test_missing_environment_fails_fast_naming_the_variable(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.delenv("ENVIRONMENT")

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert "ENVIRONMENT (missing; one of development, test, production)" in message
    assert DB_SECRET not in message


def test_environment_has_no_default() -> None:
    assert Settings.model_fields["environment"].is_required()


@pytest.mark.parametrize("value", ["", "staging", "prod"])
def test_unknown_environment_is_rejected(clean_env: pytest.MonkeyPatch, value: str) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", value)

    with pytest.raises(SettingsError, match="ENVIRONMENT"):
        get_settings()


def test_short_api_token_is_rejected_at_settings_load(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("API_AUTH_TOKEN", SHORT_TOKEN_SECRET)

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert f"API_AUTH_TOKEN (must be at least {MIN_API_AUTH_TOKEN_LENGTH} characters" in message
    assert SHORT_TOKEN_SECRET not in message
    assert DB_SECRET not in message


def test_api_token_length_boundary(settings_factory: SettingsFactory) -> None:
    with pytest.raises(ValidationError):
        settings_factory(api_auth_token="x" * (MIN_API_AUTH_TOKEN_LENGTH - 1))

    token = "x" * MIN_API_AUTH_TOKEN_LENGTH
    assert settings_factory(api_auth_token=token).api_auth_token.get_secret_value() == token


def test_api_token_in_production_is_rejected(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("CORS_ORIGINS", "https://app.example.com")
    clean_env.setenv("API_AUTH_TOKEN", TOKEN_SECRET)

    with pytest.raises(SettingsError) as excinfo:
        get_settings()

    message = str(excinfo.value)
    assert "API_AUTH_TOKEN (must be unset in production" in message
    assert TOKEN_SECRET not in message
    assert DB_SECRET not in message


def test_blank_api_token_is_allowed_in_production(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("CORS_ORIGINS", "https://app.example.com")
    clean_env.setenv("FRONTEND_URL", "https://app.example.com")
    clean_env.setenv("SESSION_SECRET", SESSION_SECRET)
    clean_env.setenv("API_AUTH_TOKEN", "  ")

    settings = get_settings()

    assert settings.is_production is True
    assert settings.api_auth_token is None


def test_production_reports_all_rule_violations(settings_factory: SettingsFactory) -> None:
    with pytest.raises(ValidationError) as excinfo:
        settings_factory(environment="production", cors_origins="*", api_auth_token=TOKEN_SECRET)

    message = str(excinfo.value)
    assert "CORS_ORIGINS" in message
    assert "API_AUTH_TOKEN" in message
    assert TOKEN_SECRET not in message


def test_production_google_without_session_secret_is_rejected(
    settings_factory: SettingsFactory,
) -> None:
    """Google configured but no session secret means sign-in is silently
    unavailable in production, so the app must refuse to start."""
    with pytest.raises(ValidationError) as excinfo:
        settings_factory(
            environment="production",
            google_client_id="id.apps.googleusercontent.com",
            google_client_secret="google-client-secret-0123456789abcdef",  # noqa: S106
            google_redirect_uri="https://api.example.com/auth/google/callback",
            session_secret=None,
        )

    assert "SESSION_SECRET must be set in production" in str(excinfo.value)


def test_production_google_with_session_secret_is_accepted(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(
        environment="production",
        google_client_id="id.apps.googleusercontent.com",
        google_client_secret="google-client-secret-0123456789abcdef",  # noqa: S106
        google_redirect_uri="https://api.example.com/auth/google/callback",
        session_secret="session-secret-0123456789abcdef0123456789",  # noqa: S106
    )

    assert settings.is_production is True
    assert settings.google_configured is True


def test_explicit_settings_ignore_the_environment(
    clean_env: pytest.MonkeyPatch, settings_factory: SettingsFactory
) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("APP_VERSION", "9.9.9")
    clean_env.setenv("API_AUTH_TOKEN", SHORT_TOKEN_SECRET)

    settings = settings_factory(environment="development", api_auth_token=None)

    assert settings.environment == "development"
    assert settings.app_version == "0.1.0"
    assert settings.api_auth_token is None


@pytest.mark.parametrize("environment", ["development", "test"])
def test_sqlite_database_url_allowed_outside_production(
    settings_factory: SettingsFactory, environment: str
) -> None:
    settings = settings_factory(
        environment=environment, database_url="sqlite:///./data/launchaudit.db"
    )

    assert settings.database_url.get_secret_value() == "sqlite:///./data/launchaudit.db"


def test_sqlite_database_url_rejected_in_production(settings_factory: SettingsFactory) -> None:
    with pytest.raises(ValidationError) as excinfo:
        settings_factory(environment="production", database_url="sqlite:///./data/launchaudit.db")

    assert "DATABASE_URL" in str(excinfo.value)


def test_postgres_database_url_accepted_in_production(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(environment="production", database_url=VALID_DB_URL)

    assert settings.is_production is True
    assert settings.database_url.get_secret_value() == VALID_DB_URL


def test_non_postgres_non_sqlite_scheme_rejected_in_development(
    settings_factory: SettingsFactory,
) -> None:
    with pytest.raises(ValidationError):
        settings_factory(
            environment="development",
            database_url="mysql://app:secret@db.internal/launchaudit",
        )


def test_new_settings_load_from_environment(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("ENVIRONMENT", "development")
    clean_env.setenv("ARTIFACT_DIR", str(tmp_path / "artifacts"))
    clean_env.setenv("ALLOW_LOOPBACK_LIVE_CHECKS", "true")
    clean_env.setenv("GEMINI_API_KEY", "gemini-key-value")
    clean_env.setenv("GROQ_API_KEY", "groq-key-value")
    clean_env.setenv("AUDIT_RATE_LIMIT_PER_HOUR", "25")

    settings = get_settings()

    assert settings.artifact_dir == tmp_path / "artifacts"
    assert settings.allow_loopback_live_checks is True
    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "gemini-key-value"
    assert settings.groq_api_key is not None
    assert settings.groq_api_key.get_secret_value() == "groq-key-value"
    assert settings.audit_rate_limit_per_hour == 25


def test_blank_ai_keys_are_unset(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("GEMINI_API_KEY", "")
    clean_env.setenv("GROQ_API_KEY", "   ")

    settings = get_settings()

    assert settings.gemini_api_key is None
    assert settings.groq_api_key is None


def test_non_positive_audit_rate_limit_is_rejected(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("AUDIT_RATE_LIMIT_PER_HOUR", "0")

    with pytest.raises(SettingsError, match="AUDIT_RATE_LIMIT_PER_HOUR"):
        get_settings()


def test_google_settings_default_to_unconfigured(settings_factory: SettingsFactory) -> None:
    settings = settings_factory()

    assert settings.google_client_id is None
    assert settings.google_client_secret is None
    assert settings.google_redirect_uri is None
    assert settings.session_secret is None
    assert settings.frontend_url == "http://localhost:3000"
    assert settings.google_configured is False
    assert settings.sessions_available is False


def test_google_configured_needs_client_id_and_secret_only(
    settings_factory: SettingsFactory,
) -> None:
    base = {
        "google_client_id": "client-id.apps.googleusercontent.com",
        "google_client_secret": "google-client-secret-value",
    }
    assert settings_factory(**base).google_configured is True
    for missing in base:
        partial = {key: value for key, value in base.items() if key != missing}
        assert settings_factory(**partial).google_configured is False


def test_blank_google_values_are_unset(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", VALID_DB_URL)
    clean_env.setenv("GOOGLE_CLIENT_ID", "   ")
    clean_env.setenv("GOOGLE_CLIENT_SECRET", "")
    clean_env.setenv("GOOGLE_REDIRECT_URI", " ")
    clean_env.setenv("SESSION_SECRET", "")

    settings = get_settings()

    assert settings.google_client_id is None
    assert settings.google_client_secret is None
    assert settings.google_redirect_uri is None
    assert settings.session_secret is None


def test_short_session_secret_is_rejected(settings_factory: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="must be at least 32 characters long"):
        settings_factory(session_secret="x" * 31)

    assert settings_factory(session_secret="x" * 32).sessions_available is True


def test_frontend_url_must_be_absolute_http_url(settings_factory: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="must be an absolute http"):
        settings_factory(frontend_url="app.example.com")

    settings = settings_factory(frontend_url="https://app.example.com/")
    assert settings.frontend_url == "https://app.example.com"


# ------------------------------------------------------------ production startup

GOOGLE_SECRET = "google-client-s3cr3t-value-0123456789"  # noqa: S105
PRODUCTION_ENV = {
    "ENVIRONMENT": "production",
    "DATABASE_URL": VALID_DB_URL,
    "SESSION_SECRET": SESSION_SECRET,
    "FRONTEND_URL": "https://app.example.com",
    "CORS_ORIGINS": "https://app.example.com,https://preview.example.com",
}
SECRET_VALUES = (DB_SECRET, SESSION_SECRET, TOKEN_SECRET, GOOGLE_SECRET, SHORT_TOKEN_SECRET)


@pytest.fixture
def production_env(clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in PRODUCTION_ENV.items():
        clean_env.setenv(name, value)
    return clean_env


def _startup_error(env: pytest.MonkeyPatch, changes: dict[str, str | None]) -> SettingsError:
    for name, value in changes.items():
        if value is None:
            env.delenv(name, raising=False)
        else:
            env.setenv(name, value)
    with pytest.raises(SettingsError) as excinfo:
        get_settings()
    return excinfo.value


def _assert_no_secret_values(message: str) -> None:
    for value in SECRET_VALUES:
        assert value not in message
    assert "db.internal" not in message


def test_valid_production_env_loads(production_env: pytest.MonkeyPatch) -> None:
    settings = get_settings()

    assert settings.is_production
    validate_startup_config(settings)


def test_valid_production_env_with_google_and_derived_redirect_loads(
    production_env: pytest.MonkeyPatch,
) -> None:
    production_env.setenv("GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")
    production_env.setenv("GOOGLE_CLIENT_SECRET", GOOGLE_SECRET)
    production_env.setenv("DEMO_LOGIN_ENABLED", "true")

    settings = get_settings()

    assert settings.google_configured
    assert settings.google_redirect_uri is None


@pytest.mark.parametrize(
    ("changes", "name", "reason"),
    [
        ({"DATABASE_URL": None}, "DATABASE_URL", "missing; must start with postgresql+psycopg://"),
        (
            {"DATABASE_URL": "sqlite:///./data/launchaudit.db"},
            "DATABASE_URL",
            "must start with postgresql+psycopg://",
        ),
        (
            {"DATABASE_URL": f"postgres://app:{DB_SECRET}@db.internal/launchaudit"},
            "DATABASE_URL",
            "must start with postgresql+psycopg://",
        ),
        ({"SESSION_SECRET": None}, "SESSION_SECRET", "missing; at least 32 characters"),
        ({"SESSION_SECRET": "   "}, "SESSION_SECRET", "missing; at least 32 characters"),
        (
            {"SESSION_SECRET": SHORT_TOKEN_SECRET},
            "SESSION_SECRET",
            "too short; at least 32 characters",
        ),
        ({"FRONTEND_URL": None}, "FRONTEND_URL", "missing; must be an https:// origin"),
        ({"FRONTEND_URL": "http://app.example.com"}, "FRONTEND_URL", "must be an https:// origin"),
        (
            {"FRONTEND_URL": "https://app.example.com/app"},
            "FRONTEND_URL",
            "must be an https:// origin with no path",
        ),
        ({"FRONTEND_URL": "app.example.com"}, "FRONTEND_URL", "must be an https:// origin"),
        ({"CORS_ORIGINS": None}, "CORS_ORIGINS", "missing; list the https:// frontend origin"),
        (
            {"CORS_ORIGINS": "https://app.example.com,*"},
            "CORS_ORIGINS",
            "must not contain '*'",
        ),
        (
            {"CORS_ORIGINS": "https://app.example.com,http://other.example.com"},
            "CORS_ORIGINS",
            "must list https:// origins only",
        ),
        (
            {"CORS_ORIGINS": "https://app.example.com/"},
            "CORS_ORIGINS",
            "with no path or trailing slash",
        ),
        (
            {"CORS_ORIGINS": "https://other.example.com"},
            "CORS_ORIGINS",
            "must include FRONTEND_URL",
        ),
        (
            {"CORS_ORIGINS": "[not json"},
            "CORS_ORIGINS",
            "must be a comma-separated list or a JSON array",
        ),
        ({"API_AUTH_TOKEN": TOKEN_SECRET}, "API_AUTH_TOKEN", "must be unset in production"),
        (
            {"GOOGLE_CLIENT_ID": "id.apps.googleusercontent.com"},
            "GOOGLE_CLIENT_SECRET",
            "missing; Google sign-in needs both",
        ),
        ({"GOOGLE_CLIENT_SECRET": GOOGLE_SECRET}, "GOOGLE_CLIENT_ID", "missing"),
        (
            {
                "GOOGLE_CLIENT_ID": "id.apps.googleusercontent.com",
                "GOOGLE_CLIENT_SECRET": GOOGLE_SECRET,
                "GOOGLE_REDIRECT_URI": "http://api.example.com/api/auth/google/callback",
            },
            "GOOGLE_REDIRECT_URI",
            "must be an https:// URL",
        ),
    ],
)
def test_each_invalid_production_variable_is_named(
    production_env: pytest.MonkeyPatch,
    changes: dict[str, str | None],
    name: str,
    reason: str,
) -> None:
    error = _startup_error(production_env, changes)
    message = str(error)

    assert message.startswith(
        "LaunchAudit cannot start in production. Fix these environment variables:"
    )
    assert f"  - {name} (" in message
    assert reason in message
    assert list(error.problems) == [name]
    _assert_no_secret_values(message)
    assert error.__cause__ is None


def test_google_secret_without_id_names_the_id_but_never_the_secret(
    production_env: pytest.MonkeyPatch,
) -> None:
    error = _startup_error(production_env, {"GOOGLE_CLIENT_SECRET": GOOGLE_SECRET})

    assert "GOOGLE_CLIENT_ID (missing" in str(error)
    assert GOOGLE_SECRET not in str(error)
    assert GOOGLE_SECRET not in repr(error)


def test_every_production_problem_is_listed_in_one_block(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("SESSION_SECRET", SHORT_TOKEN_SECRET)
    clean_env.setenv("FRONTEND_URL", "http://app.example.com")
    clean_env.setenv("CORS_ORIGINS", "*")
    clean_env.setenv("API_AUTH_TOKEN", TOKEN_SECRET)
    clean_env.setenv("GOOGLE_CLIENT_SECRET", GOOGLE_SECRET)
    clean_env.setenv("MAX_REQUEST_BYTES", "not-a-number-xyz")

    error = _startup_error(clean_env, {})
    message = str(error)
    lines = message.splitlines()

    assert lines[0] == "LaunchAudit cannot start in production. Fix these environment variables:"
    names = [line.split(" (", 1)[0].removeprefix("  - ") for line in lines[1:-1]]
    assert names == [
        "DATABASE_URL",
        "SESSION_SECRET",
        "FRONTEND_URL",
        "CORS_ORIGINS",
        "API_AUTH_TOKEN",
        "GOOGLE_CLIENT_ID",
        "MAX_REQUEST_BYTES",
    ]
    assert lines[-1] == "Values are never shown."
    _assert_no_secret_values(message)
    assert "not-a-number-xyz" not in message


def test_production_error_matches_the_documented_shape(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("DATABASE_URL", "sqlite:///./data/launchaudit.db")
    clean_env.setenv("FRONTEND_URL", "http://app.example.com")
    clean_env.setenv("CORS_ORIGINS", "https://app.example.com")

    assert str(_startup_error(clean_env, {})) == "\n".join(
        [
            "LaunchAudit cannot start in production. Fix these environment variables:",
            "  - DATABASE_URL (must start with postgresql+psycopg://)",
            "  - SESSION_SECRET (missing; at least 32 characters)",
            "  - FRONTEND_URL (must be an https:// origin with no path, "
            "e.g. https://app.example.com)",
            "Values are never shown.",
        ]
    )


def test_non_production_errors_use_the_same_block(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "development")
    clean_env.setenv("SESSION_SECRET", SHORT_TOKEN_SECRET)

    message = str(_startup_error(clean_env, {}))

    assert message.startswith("LaunchAudit cannot start. Fix these environment variables:")
    assert "  - DATABASE_URL (missing)" in message
    assert "  - SESSION_SECRET (must be at least 32 characters long)" in message
    assert SHORT_TOKEN_SECRET not in message


def test_non_production_does_not_apply_production_rules(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("ENVIRONMENT", "development")
    clean_env.setenv("DATABASE_URL", "sqlite:///./data/launchaudit.db")
    clean_env.setenv("GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")

    settings = get_settings()

    assert settings.google_configured is False
    validate_startup_config(settings)


PRODUCTION_VALUES = {
    "environment": "production",
    "session_secret": SESSION_SECRET,
    "frontend_url": "https://app.example.com",
    "cors_origins": ["https://app.example.com"],
}


def test_startup_validation_of_injected_settings_lists_everything(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(
        environment="production",
        session_secret=None,
        google_client_id="id.apps.googleusercontent.com",
    )

    with pytest.raises(SettingsError) as excinfo:
        validate_startup_config(settings)

    assert list(excinfo.value.problems) == [
        "SESSION_SECRET",
        "FRONTEND_URL",
        "CORS_ORIGINS",
        "GOOGLE_CLIENT_SECRET",
    ]


@pytest.mark.parametrize(
    ("google", "valid"),
    [
        ({}, True),
        ({"google_client_id": "id", "google_client_secret": GOOGLE_SECRET}, True),
        (
            {
                "google_client_id": "id",
                "google_client_secret": GOOGLE_SECRET,
                "google_redirect_uri": "https://app.example.com/api/auth/google/callback",
            },
            True,
        ),
        ({"google_client_id": "id"}, False),
        ({"google_client_secret": GOOGLE_SECRET}, False),
        ({"google_redirect_uri": "https://api.example.com/api/auth/google/callback"}, False),
    ],
)
def test_google_settings_are_all_or_nothing_in_production(
    settings_factory: SettingsFactory, google: dict[str, str], valid: bool
) -> None:
    settings = settings_factory(**PRODUCTION_VALUES, **google)

    if valid:
        validate_startup_config(settings)
    else:
        with pytest.raises(SettingsError) as excinfo:
            validate_startup_config(settings)
        assert GOOGLE_SECRET not in str(excinfo.value)


GOOGLE_PAIR = {"google_client_id": "id", "google_client_secret": GOOGLE_SECRET}


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://app.example.com/api/auth/google/callback",
        "https://APP.example.com/api/auth/google/callback",
        "https://app.example.com:443/api/auth/google/callback",
    ],
)
def test_production_redirect_uri_on_the_frontend_callback_is_accepted(
    settings_factory: SettingsFactory, redirect_uri: str
) -> None:
    settings = settings_factory(
        **PRODUCTION_VALUES, **GOOGLE_PAIR, google_redirect_uri=redirect_uri
    )

    validate_startup_config(settings)


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://evil.example.net/api/auth/google/callback",  # another site
        "https://api.example.com/api/auth/google/callback",  # another host
        "https://sub.app.example.com/api/auth/google/callback",  # a subdomain
        "https://app.example.com:8443/api/auth/google/callback",  # another port
        "https://app.example.com/auth/google/callback",  # wrong path
        "https://app.example.com/api/auth/google/callback/",  # trailing slash
        "https://app.example.com/api/auth/google/callback?next=/x",  # query
        "https://user@app.example.com/api/auth/google/callback",  # userinfo
    ],
)
def test_production_redirect_uri_off_the_frontend_callback_is_rejected(
    settings_factory: SettingsFactory, redirect_uri: str
) -> None:
    settings = settings_factory(
        **PRODUCTION_VALUES, **GOOGLE_PAIR, google_redirect_uri=redirect_uri
    )

    with pytest.raises(SettingsError) as excinfo:
        validate_startup_config(settings)

    message = str(excinfo.value)
    assert list(excinfo.value.problems) == ["GOOGLE_REDIRECT_URI"]
    assert "must be FRONTEND_URL + /api/auth/google/callback" in message
    # Named by variable only: neither the URI nor any of its parts leak.
    assert redirect_uri not in message
    for part in ("evil.example.net", "api.example.com", "sub.app", "8443", "next=", "user@"):
        assert part not in message
    assert GOOGLE_SECRET not in message


def test_production_env_redirect_uri_on_another_origin_is_named(
    production_env: pytest.MonkeyPatch,
) -> None:
    error = _startup_error(
        production_env,
        {
            "GOOGLE_CLIENT_ID": "id.apps.googleusercontent.com",
            "GOOGLE_CLIENT_SECRET": GOOGLE_SECRET,
            "GOOGLE_REDIRECT_URI": "https://evil.example.net/api/auth/google/callback",
        },
    )

    message = str(error)
    assert list(error.problems) == ["GOOGLE_REDIRECT_URI"]
    assert "  - GOOGLE_REDIRECT_URI (must be FRONTEND_URL + /api/auth/google/callback" in message
    assert "evil.example.net" not in message
    _assert_no_secret_values(message)


def test_redirect_uri_origin_rule_is_production_only(settings_factory: SettingsFactory) -> None:
    settings = settings_factory(
        **GOOGLE_PAIR,
        google_redirect_uri="http://localhost:8000/api/auth/google/callback",
        session_secret=SESSION_SECRET,
    )

    validate_startup_config(settings)


def test_config_check_cli_prints_the_block_and_exits_non_zero(
    clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_env.setenv("ENVIRONMENT", "production")
    clean_env.setenv("SESSION_SECRET", SHORT_TOKEN_SECRET)

    with pytest.raises(SystemExit) as excinfo:
        config_main()

    captured = capsys.readouterr()
    assert excinfo.value.code == 1
    assert "LaunchAudit cannot start in production" in captured.err
    assert "SESSION_SECRET (too short" in captured.err
    assert SHORT_TOKEN_SECRET not in captured.err + captured.out


def test_config_check_cli_reports_ok(
    production_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_main()

    assert "configuration OK (ENVIRONMENT=production)" in capsys.readouterr().out
