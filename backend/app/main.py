"""Application factory: settings, logging, middleware, error handlers, routers.

There is deliberately no module-level app, so importing this module never reads
configuration. Serve it with `uvicorn app.main:create_app --factory`.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routers import auth, domains, health, reports, runs
from app.core.config import (
    Settings,
    SettingsError,
    exit_with_config_error,
    get_settings,
    validate_startup_config,
)
from app.core.csrf import CSRFMiddleware
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.security import (
    CORSMiddlewareWithErrorEnvelope,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.services.runs.maintenance import run_startup_maintenance

API_PREFIX = "/api"
OPENAPI_URL = f"{API_PREFIX}/openapi.json"
DOCS_URL = f"{API_PREFIX}/docs"
DOCS_OAUTH2_REDIRECT_URL = f"{DOCS_URL}/oauth2-redirect"

CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
CORS_HEADERS = ["Authorization", "Content-Type", "X-CSRF-Token"]

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the API.

    With injected `settings` (tests, scripts) an invalid configuration raises
    `SettingsError`. Without them, settings come from the environment: this
    is the server path (`uvicorn app.main:create_app --factory`), so an
    invalid configuration prints one readable block listing every bad
    variable to stderr and exits with status 1 instead of a traceback.
    """
    if settings is not None:
        return _build_app(settings)
    try:
        return _build_app(get_settings())
    except SettingsError as exc:
        exit_with_config_error(exc)


def _build_app(settings: Settings) -> FastAPI:
    configure_logging(settings.log_level)
    validate_startup_config(settings)

    production = settings.is_production

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        run_startup_maintenance(settings)
        yield

    app = FastAPI(
        lifespan=lifespan,
        title="LaunchAudit API",
        version=settings.app_version,
        openapi_url=None if production else OPENAPI_URL,
        docs_url=None if production else DOCS_URL,
        swagger_ui_oauth2_redirect_url=None if production else DOCS_OAUTH2_REDIRECT_URL,
        redoc_url=None,
    )
    app.state.settings = settings

    register_exception_handlers(app, hsts=production)

    # Middleware added last runs first:
    # security headers -> CORS -> size limit -> CSRF -> app.
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(
        CORSMiddlewareWithErrorEnvelope,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=CORS_METHODS,
        allow_headers=CORS_HEADERS,
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=production,
        csp_exempt_paths=() if production else (DOCS_URL, DOCS_OAUTH2_REDIRECT_URL),
    )

    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(auth.router, prefix=API_PREFIX)
    app.include_router(runs.router, prefix=API_PREFIX)
    app.include_router(reports.router, prefix=API_PREFIX)
    app.include_router(domains.router, prefix=API_PREFIX)

    logger.info(
        "Application configured",
        extra={"environment": settings.environment, "version": settings.app_version},
    )
    return app
