"""CSRF protection for cookie-authenticated, state-changing requests.

Double-submit token: sign-in (and `GET /api/auth/csrf`) sets a readable
`launchaudit_csrf` cookie; the frontend echoes it in the `X-CSRF-Token`
header. A cross-site page can make the browser send cookies but can neither
read the cookie nor set a custom header, so a matching header proves the
request came from our own pages.

Rules, applied to POST, PUT, PATCH and DELETE:

1. Every such request: if an `Origin` header is present it must be one we
   trust (a configured CORS origin, the frontend origin, or the API's own
   origin), with or without a session cookie. Otherwise 403. This stops
   login CSRF: a cross-site form POST to `/api/auth/demo-login` carries no
   session cookie but would otherwise sign the victim's browser in to an
   account the attacker created. Requests with no `Origin` header (curl,
   server-side callers, API clients using a Bearer header) pass this rule.
   Browser requests through the Next.js proxy carry Origin = FRONTEND_URL,
   which is trusted.
2. Only requests carrying the session cookie: the `X-CSRF-Token` header
   must equal the `launchaudit_csrf` cookie (constant-time). Otherwise 403.
   Requests without the cookie (guest audits, Bearer API clients) are not
   cookie-authenticated and skip this rule.

Rejections use the standard envelope with code `csrf_failed`. The middleware
is pure ASGI and reads settings from the app (`app.state.settings`), so it
needs no constructor arguments.
"""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.requests import cookie_parser
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    constant_time_equals,
)

CSRF_FAILED_CODE: Final = "csrf_failed"
STATE_CHANGING_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_MISMATCH_MESSAGE: Final = "Missing or invalid CSRF token. Reload the page and try again."
_ORIGIN_MESSAGE: Final = "Cross-site request blocked."


def normalise_origin(value: str) -> str | None:
    """`scheme://host[:port]` in lower case, or None when not an http(s) origin."""
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


def trusted_origins(cors_origins: list[str], frontend_url: str) -> frozenset[str]:
    """The origins allowed to make state-changing requests."""
    origins = {normalise_origin(origin) for origin in [*cors_origins, frontend_url]}
    return frozenset(origin for origin in origins if origin is not None)


def _own_origin(scope: Scope, headers: Headers) -> str | None:
    host = headers.get("host")
    if not host:
        return None
    return normalise_origin(f"{scope.get('scheme', 'http')}://{host}")


def csrf_failed_response(message: str = _MISMATCH_MESSAGE) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"error": {"code": CSRF_FAILED_CODE, "message": message}},
    )


class CSRFMiddleware:
    """Reject cross-site state-changing requests, and cookie-authenticated
    ones without the CSRF token."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method", "GET") not in STATE_CHANGING_METHODS:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is not None and not self._origin_allowed(scope, headers, origin):
            await csrf_failed_response(_ORIGIN_MESSAGE)(scope, receive, send)
            return

        cookies = cookie_parser(headers.get("cookie", ""))
        if not cookies.get(SESSION_COOKIE_NAME):
            await self.app(scope, receive, send)
            return

        if not constant_time_equals(headers.get(CSRF_HEADER_NAME), cookies.get(CSRF_COOKIE_NAME)):
            await csrf_failed_response()(scope, receive, send)
            return

        await self.app(scope, receive, send)

    @staticmethod
    def _origin_allowed(scope: Scope, headers: Headers, origin: str) -> bool:
        normalised = normalise_origin(origin)
        if normalised is None:  # "null" and other opaque origins
            return False
        app = scope.get("app")
        settings = getattr(getattr(app, "state", None), "settings", None)
        allowed: set[str] = set()
        if settings is not None:
            allowed |= trusted_origins(list(settings.cors_origins), settings.frontend_url)
        own = _own_origin(scope, headers)
        if own is not None:
            allowed.add(own)
        return normalised in allowed
