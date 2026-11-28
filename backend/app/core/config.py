"""Application settings.

This module is the ONLY place in the backend that reads environment variables.
Everything else receives a `Settings` instance (via `get_settings()` or
`request.app.state.settings`).
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    BeforeValidator,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"

DATABASE_URL_SCHEME = "postgresql+psycopg://"
SQLITE_DATABASE_URL_SCHEME = "sqlite://"
MIN_API_AUTH_TOKEN_LENGTH = 32
MIN_SESSION_SECRET_LENGTH = 32
GOOGLE_CALLBACK_PATH = "/api/auth/google/callback"

Environment = Literal["development", "test", "production"]
LogLevel = Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]


def _split_comma_separated(value: Any) -> Any:
    """Accept `a,b,c` (or a JSON array string) from the environment."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            try:
                value = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError("must be a comma-separated list or a JSON array") from exc
        else:
            value = stripped.split(",")
    if isinstance(value, list | tuple):
        return [str(item).strip() for item in value if str(item).strip()]
    return value


CommaSeparatedList = Annotated[list[str], NoDecode, BeforeValidator(_split_comma_separated)]


class Settings(BaseSettings):
    """Typed, validated configuration loaded from env vars and `backend/.env`."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Required on purpose: a missing ENVIRONMENT must not silently mean "development".
    environment: Environment
    database_url: SecretStr
    cors_origins: CommaSeparatedList = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )
    max_request_bytes: int = Field(default=10_485_760, gt=0)
    api_auth_token: SecretStr | None = None
    log_level: LogLevel = "INFO"
    app_version: str = "0.1.0"
    # Persistent storage for uploads and screenshots. Mount a volume here in
    # production (see docs/deployment-azure.md). ARTIFACT_DIR is the old name.
    artifact_dir: Path = Field(
        default=BACKEND_DIR / "artifacts",
        validation_alias=AliasChoices("ARTIFACTS_DIR", "ARTIFACT_DIR", "artifact_dir"),
    )
    allow_loopback_live_checks: bool = False
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    audit_rate_limit_per_hour: int = Field(default=10, gt=0)
    # Demo sign-ins per hour per client IP. Each one creates a fresh user, so
    # without this a script could mint users to dodge the audit limit.
    demo_login_rate_limit_per_hour: int = Field(default=5, gt=0)
    # Domain verification calls per hour per caller (user, else client IP).
    # Each check does a DNS lookup and an outbound fetch.
    domain_token_rate_limit_per_hour: int = Field(default=30, gt=0)
    domain_check_rate_limit_per_hour: int = Field(default=30, gt=0)
    # Google sign-in (all optional: the app runs fully without them, with
    # guest runs and demo sign-in instead). See docs/google-signin-setup.md.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_uri: str | None = None
    # Signs session tokens (HS256). Unset or short means no session can be
    # issued, so sign-in is unavailable; it never fails open.
    session_secret: SecretStr | None = None
    # Public origin of the frontend; the Google callback redirects here.
    frontend_url: str = "http://localhost:3000"
    # Demo sign-in: always available outside production; in production only
    # when explicitly enabled. Each demo sign-in gets its own fresh user.
    demo_login_enabled: bool = False
    # Run reliability: a run that has not reported progress for
    # run_stale_after_seconds, or has run longer than run_timeout_seconds, is
    # failed with a reason.
    run_timeout_seconds: int = Field(default=900, gt=0)
    run_heartbeat_seconds: int = Field(default=15, gt=0)
    run_stale_after_seconds: int = Field(default=180, gt=0)
    # Reverse proxies in front of the API (Vercel rewrite, Azure ingress).
    # The client IP is read from X-Forwarded-For this many hops from the right.
    trusted_proxy_hops: int = Field(default=1, ge=0, le=5)
    # Glob-style path patterns the scanner skips by default (tests, fixtures,
    # examples, vendored and built code). See docs/decisions.md.
    scan_exclude_patterns: CommaSeparatedList = Field(
        default_factory=lambda: [
            "tests/**",
            "test/**",
            "**/tests/**",
            "**/test/**",
            "**/__tests__/**",
            "**/*.test.*",
            "**/*.spec.*",
            "**/fixtures/**",
            "**/demo-app/**",
            "demo-app/**",
            "**/examples/**",
            "examples/**",
            "**/node_modules/**",
            "**/vendor/**",
            "**/dist/**",
            "**/build/**",
        ]
    )

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: SecretStr) -> SecretStr:
        url = value.get_secret_value()
        if not (url.startswith(DATABASE_URL_SCHEME) or url.startswith(SQLITE_DATABASE_URL_SCHEME)):
            raise ValueError(
                f"must use the {DATABASE_URL_SCHEME} or {SQLITE_DATABASE_URL_SCHEME} scheme"
            )
        return value

    @field_validator("api_auth_token", mode="before")
    @classmethod
    def _empty_token_is_unset(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("gemini_api_key", "groq_api_key", mode="before")
    @classmethod
    def _empty_ai_key_is_unset(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "google_client_id",
        "google_client_secret",
        "google_redirect_uri",
        "session_secret",
        mode="before",
    )
    @classmethod
    def _empty_auth_value_is_unset(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("session_secret")
    @classmethod
    def _check_session_secret_strength(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_SESSION_SECRET_LENGTH:
            raise ValueError(f"must be at least {MIN_SESSION_SECRET_LENGTH} characters long")
        return value

    @field_validator("frontend_url")
    @classmethod
    def _check_frontend_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("must be an absolute http(s) URL")
        return url

    @field_validator("api_auth_token")
    @classmethod
    def _check_token_strength(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_API_AUTH_TOKEN_LENGTH:
            raise ValueError(f"must be at least {MIN_API_AUTH_TOKEN_LENGTH} characters long")
        return value

    @field_validator("environment", mode="before")
    @classmethod
    def _normalise_environment(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_production_rules(self) -> Settings:
        if self.environment != "production":
            return self
        problems: list[str] = []
        if not self.database_url.get_secret_value().startswith(DATABASE_URL_SCHEME):
            problems.append(f"DATABASE_URL must use the {DATABASE_URL_SCHEME} scheme in production")
        if "*" in self.cors_origins:
            problems.append("CORS_ORIGINS must list explicit origins in production, not '*'")
        if self.api_auth_token is not None:
            problems.append(
                "API_AUTH_TOKEN must not be set in production: the shared-token auth stub "
                "is for development and test only"
            )
        if self.google_configured and self.session_secret is None:
            problems.append(
                "SESSION_SECRET must be set in production when Google sign-in is "
                "configured, or sign-in is silently unavailable"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def google_configured(self) -> bool:
        """True when the Google OAuth client ID and secret are both set.

        GOOGLE_REDIRECT_URI is optional: when unset the auth service derives it
        as FRONTEND_URL + /api/auth/google/callback. Sign-in additionally needs
        SESSION_SECRET (`sessions_available`).
        """
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def sessions_available(self) -> bool:
        """True when session tokens can be issued (a secret is configured)."""
        return self.session_secret is not None


class _ExplicitSettings(Settings):
    """`Settings` that only accepts values passed to the constructor."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def settings_from_values(**values: Any) -> Settings:
    """Build validated settings from explicit values only.

    Neither environment variables nor `backend/.env` are consulted, so the result
    is fully determined by the arguments (scripts, tests). Raises
    `pydantic.ValidationError` on invalid values, like `Settings(...)`.
    """
    return _ExplicitSettings(**values)


# ------------------------------------------------------------ startup validation
#
# Production rules (ENVIRONMENT=production). Every violation is collected and
# reported together, by variable name only, so a deploy is fixed in one pass:
#
#   DATABASE_URL          required, must start with postgresql+psycopg://
#   SESSION_SECRET        required, at least 32 characters
#   FRONTEND_URL          required, an https origin with no path
#   CORS_ORIGINS          required, https origins only (no path, no trailing
#                         slash, no "*"), and must include FRONTEND_URL, since
#                         the frontend calls the API with credentials
#   API_AUTH_TOKEN        must be unset
#   GOOGLE_CLIENT_ID and  all-or-nothing: if either one (or GOOGLE_REDIRECT_URI)
#   GOOGLE_CLIENT_SECRET  is set, both must be set
#   GOOGLE_REDIRECT_URI   optional; when set, an https URL on the FRONTEND_URL
#                         origin with path /api/auth/google/callback (no query).
#                         When unset it is FRONTEND_URL + /api/auth/google/callback
#   DEMO_LOGIN_ENABLED    optional
#
# A variable set to only whitespace counts as unset.

Problems = dict[str, list[str]]

_HTTPS_ORIGIN_HINT = "must be an https:// origin with no path, e.g. https://app.example.com"
_GOOGLE_PAIR_HINT = (
    "Google sign-in needs both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET; "
    "set both or leave all GOOGLE_* unset"
)
_REPORT_ORDER: tuple[str, ...] = (
    "ENVIRONMENT",
    "DATABASE_URL",
    "SESSION_SECRET",
    "FRONTEND_URL",
    "CORS_ORIGINS",
    "API_AUTH_TOKEN",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REDIRECT_URI",
)


@dataclass(frozen=True, slots=True)
class _ProductionInputs:
    """Plain values the production rules look at. None means "not set"."""

    database_url: str | None
    session_secret: str | None
    frontend_url: str | None
    cors_origins: list[str] | None
    cors_unparseable: bool
    api_auth_token: str | None
    google_client_id: str | None
    google_client_secret: str | None
    google_redirect_uri: str | None


def _add(problems: Problems, name: str, reason: str) -> None:
    reasons = problems.setdefault(name, [])
    if reason not in reasons:
        reasons.append(reason)


def _is_https_origin(value: str) -> bool:
    """True for `https://host[:port]` with no path, query, fragment or userinfo."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and not parts.path
        and not parts.query
        and not parts.fragment
    )


def _is_https_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and not parts.fragment


def _check_cors(problems: Problems, inputs: _ProductionInputs, *, frontend_ok: bool) -> None:
    if inputs.cors_unparseable:
        _add(problems, "CORS_ORIGINS", "must be a comma-separated list or a JSON array")
        return
    if not inputs.cors_origins:
        _add(
            problems,
            "CORS_ORIGINS",
            "missing; list the https:// frontend origin(s), including FRONTEND_URL",
        )
        return
    origins = inputs.cors_origins
    if "*" in origins:
        _add(problems, "CORS_ORIGINS", "must not contain '*'")
    if any(origin != "*" and not _is_https_origin(origin) for origin in origins):
        _add(
            problems,
            "CORS_ORIGINS",
            "must list https:// origins only, with no path or trailing slash",
        )
    listed = {origin.lower() for origin in origins}
    if (
        frontend_ok
        and inputs.frontend_url is not None
        and inputs.frontend_url.lower() not in listed
    ):
        _add(problems, "CORS_ORIGINS", "must include FRONTEND_URL")


def _check_google(problems: Problems, inputs: _ProductionInputs) -> None:
    wants_google = bool(
        inputs.google_client_id or inputs.google_client_secret or inputs.google_redirect_uri
    )
    if wants_google and not inputs.google_client_id:
        _add(problems, "GOOGLE_CLIENT_ID", f"missing; {_GOOGLE_PAIR_HINT}")
    if wants_google and not inputs.google_client_secret:
        _add(problems, "GOOGLE_CLIENT_SECRET", f"missing; {_GOOGLE_PAIR_HINT}")
    redirect_uri = inputs.google_redirect_uri
    if not redirect_uri:
        return
    if not _is_https_url(redirect_uri):
        _add(
            problems,
            "GOOGLE_REDIRECT_URI",
            f"must be an https:// URL, or unset to use FRONTEND_URL + {GOOGLE_CALLBACK_PATH}",
        )
        return
    frontend_url = inputs.frontend_url
    # A bad FRONTEND_URL is reported on its own; the origin rule needs a good one.
    if (
        frontend_url
        and _is_https_origin(frontend_url)
        and not _is_frontend_callback(redirect_uri, frontend_url)
    ):
        _add(
            problems,
            "GOOGLE_REDIRECT_URI",
            f"must be FRONTEND_URL + {GOOGLE_CALLBACK_PATH} (same origin, that path, "
            "no query), or unset to use exactly that",
        )


def _origin_parts(value: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) with the default port filled in, or None."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname or parts.username is not None or parts.password is not None:
        return None
    scheme = parts.scheme.lower()
    default_port = 443 if scheme == "https" else 80
    return scheme, parts.hostname.lower().rstrip("."), port or default_port


def _is_frontend_callback(redirect_uri: str, frontend_url: str) -> bool:
    """True when the redirect URI is the frontend origin plus the callback path.

    Google sends the authorization code to this URI, so any other origin
    or path would hand codes to a server we do not control.
    """
    redirect_origin = _origin_parts(redirect_uri)
    if redirect_origin is None or redirect_origin != _origin_parts(frontend_url):
        return False
    parts = urlsplit(redirect_uri)
    return parts.path == GOOGLE_CALLBACK_PATH and not parts.query and not parts.fragment


def _production_problems(inputs: _ProductionInputs, *, check_api_token: bool = True) -> Problems:
    """Every production rule violation, keyed by variable name. Never includes values."""
    problems: Problems = {}

    if not inputs.database_url:
        _add(problems, "DATABASE_URL", f"missing; must start with {DATABASE_URL_SCHEME}")
    elif not inputs.database_url.startswith(DATABASE_URL_SCHEME):
        _add(problems, "DATABASE_URL", f"must start with {DATABASE_URL_SCHEME}")

    if not inputs.session_secret:
        _add(
            problems, "SESSION_SECRET", f"missing; at least {MIN_SESSION_SECRET_LENGTH} characters"
        )
    elif len(inputs.session_secret) < MIN_SESSION_SECRET_LENGTH:
        _add(
            problems,
            "SESSION_SECRET",
            f"too short; at least {MIN_SESSION_SECRET_LENGTH} characters",
        )

    frontend_ok = False
    if not inputs.frontend_url:
        _add(problems, "FRONTEND_URL", f"missing; {_HTTPS_ORIGIN_HINT}")
    elif not _is_https_origin(inputs.frontend_url):
        _add(problems, "FRONTEND_URL", _HTTPS_ORIGIN_HINT)
    else:
        frontend_ok = True

    _check_cors(problems, inputs, frontend_ok=frontend_ok)

    if check_api_token and inputs.api_auth_token:
        _add(
            problems,
            "API_AUTH_TOKEN",
            "must be unset in production; the shared-token stub is for development and test",
        )

    _check_google(problems, inputs)
    return problems


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


def _inputs_from_settings(settings: Settings) -> _ProductionInputs:
    fields_set = settings.model_fields_set
    return _ProductionInputs(
        database_url=settings.database_url.get_secret_value(),
        session_secret=_secret(settings.session_secret),
        frontend_url=settings.frontend_url if "frontend_url" in fields_set else None,
        cors_origins=list(settings.cors_origins) if "cors_origins" in fields_set else None,
        cors_unparseable=False,
        api_auth_token=_secret(settings.api_auth_token),
        google_client_id=settings.google_client_id,
        google_client_secret=_secret(settings.google_client_secret),
        google_redirect_uri=settings.google_redirect_uri,
    )


class _RawEnvironment(BaseSettings):
    """The production-relevant variables as raw strings, without validation.

    Lets startup report every production problem at once, even when another
    field fails validation and no `Settings` can be built.
    """

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    environment: str | None = None
    database_url: str | None = None
    session_secret: str | None = None
    frontend_url: str | None = None
    cors_origins: Annotated[str | None, NoDecode] = None
    api_auth_token: str | None = None
    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_redirect_uri: str | None = None


def _read_raw_environment() -> _RawEnvironment | None:
    env_file = Settings.model_config.get("env_file")
    try:
        return _RawEnvironment(_env_file=env_file)  # type: ignore[call-arg]
    except (ValidationError, OSError, UnicodeDecodeError):
        return None


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip() or None


def _inputs_from_raw(raw: _RawEnvironment) -> _ProductionInputs:
    cors_origins: list[str] | None = None
    cors_unparseable = False
    cors_raw = _blank_to_none(raw.cors_origins)
    if cors_raw is not None:
        try:
            cors_origins = _split_comma_separated(cors_raw)
        except ValueError:
            cors_unparseable = True
    frontend_url = _blank_to_none(raw.frontend_url)
    return _ProductionInputs(
        database_url=_blank_to_none(raw.database_url),
        session_secret=_blank_to_none(raw.session_secret),
        frontend_url=frontend_url.rstrip("/") if frontend_url else None,
        cors_origins=cors_origins,
        cors_unparseable=cors_unparseable,
        api_auth_token=_blank_to_none(raw.api_auth_token),
        google_client_id=_blank_to_none(raw.google_client_id),
        google_client_secret=_blank_to_none(raw.google_client_secret),
        google_redirect_uri=_blank_to_none(raw.google_redirect_uri),
    )


def _error_reason(error: Any) -> str:
    return str(error.get("msg", "is invalid")).removeprefix("Value error, ")


def _field_problems(exc: ValidationError, *, include_model_errors: bool) -> Problems:
    """Per-variable problems from a settings `ValidationError`, without input values."""
    problems: Problems = {}
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        location = error.get("loc") or ()
        if not location:
            if include_model_errors:
                _add(problems, "", _error_reason(error))
            continue
        name = str(location[0]).upper()
        if error.get("type") != "missing":
            _add(problems, name, _error_reason(error))
        elif name == "ENVIRONMENT":
            _add(problems, name, "missing; one of development, test, production")
        else:
            _add(problems, name, "missing")
    return problems


def format_config_problems(problems: Problems, *, production: bool) -> str:
    """One readable block naming every bad variable. Contains no values."""
    where = " in production" if production else ""
    lines = [f"LaunchAudit cannot start{where}. Fix these environment variables:"]

    def order(name: str) -> tuple[int, str]:
        rank = _REPORT_ORDER.index(name) if name in _REPORT_ORDER else len(_REPORT_ORDER)
        return (rank, name)

    for name in sorted(problems, key=order):
        detail = "; ".join(problems[name])
        lines.append(f"  - {name} ({detail})" if name else f"  - {detail}")
    lines.append("Values are never shown.")
    return "\n".join(lines)


class SettingsError(RuntimeError):
    """Raised when the configuration is missing or invalid.

    The message names the offending variables but never includes their values.
    `problems` maps each variable name to its reasons.
    """

    def __init__(self, message: str, *, problems: Problems | None = None) -> None:
        super().__init__(message)
        self.problems: Problems = problems or {}


def _raise_problems(problems: Problems, *, production: bool) -> NoReturn:
    raise SettingsError(format_config_problems(problems, production=production), problems=problems)


def validate_startup_config(settings: Settings) -> None:
    """Refuse to start on configuration that would break production.

    Called by the app factory. In production every rule in the table above is
    checked and all violations are raised together as one `SettingsError`.
    API_AUTH_TOKEN is the exception: `Settings` already rejects it when built
    in production (and `get_settings` reports it), and the auth dependency
    ignores it there. Outside production a missing SESSION_SECRET only logs a
    loud warning, so sign-in being unavailable is never a surprise.
    """
    if settings.is_production:
        problems = _production_problems(_inputs_from_settings(settings), check_api_token=False)
        if problems:
            _raise_problems(problems, production=True)
        return
    if settings.session_secret is None:
        logger.warning(
            "SESSION_SECRET is not set: sign-in is DISABLED in this environment. "
            "Set SESSION_SECRET (at least %d characters) to enable Google and "
            "demo sign-in.",
            MIN_SESSION_SECRET_LENGTH,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once, failing fast with one readable, value-free message.

    In production the full rule set is also checked against the raw
    environment, so every missing or invalid variable is listed at once, even
    when another field cannot be parsed at all.
    """
    raw = _read_raw_environment()
    production = raw is not None and (raw.environment or "").strip().lower() == "production"
    settings: Settings | None = None
    problems: Problems = {}
    try:
        settings = Settings()  # type: ignore[call-arg]  # values come from the environment
    except ValidationError as exc:
        # In production the model-level rules are re-checked below, by name.
        problems = _field_problems(exc, include_model_errors=not production)
    if production and raw is not None:
        # Production reasons replace generic field errors for the same variable.
        problems.update(_production_problems(_inputs_from_raw(raw)))
    if settings is None or problems:
        _raise_problems(problems or {"": ["the configuration is invalid"]}, production=production)
    return settings


def exit_with_config_error(exc: SettingsError) -> NoReturn:
    """Print the configuration error as one block on stderr and exit with status 1.

    Used on the server start path so operators see the list, not a traceback.
    """
    sys.stderr.write(f"\n{exc}\n\n")
    sys.stderr.flush()
    raise SystemExit(1)


def main() -> None:
    """`python -m app.core.config`: check the configuration without starting the API."""
    try:
        settings = get_settings()
        validate_startup_config(settings)
    except SettingsError as exc:
        exit_with_config_error(exc)
    sys.stdout.write(f"LaunchAudit configuration OK (ENVIRONMENT={settings.environment})\n")


if __name__ == "__main__":
    main()
