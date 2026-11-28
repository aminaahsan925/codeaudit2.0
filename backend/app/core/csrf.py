"""CSRF protection for cookie-authenticated, state-changing requests.

Stub created by the release lead; the sign-in work implements it.
"""

from starlette.types import ASGIApp, Receive, Scope, Send


class CSRFMiddleware:
    """Pass-through until implemented."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)
