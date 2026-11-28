"""Domain ownership verification for live checks.

The server issues the token: the client asks for one for its live URL
(`issue_domain_token`), the site owner serves it at
https://<host>/.well-known/launchaudit-verification.txt, and each run
fetches exactly that URL and compares it with the stored token. Only the
host of the user's URL is used: its scheme, port, path and query never
change where the file is fetched from, and redirects are not followed, so
a token served anywhere else (another path, the home page, a meta tag,
another host) proves nothing. A client-supplied token is never accepted.

Tokens are scoped to (host, owner): a signed-in user's token is theirs
alone. Guests share one token per host, since a guest has no identity and
the served file is public anyway.

Verification fetches go through the SSRF-safe client, so a verification
attempt can never be used to probe internal addresses.
"""

from __future__ import annotations

import hmac
import ipaddress
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from app.core.errors import AppError
from app.repositories.domain_verifications import DomainVerificationRepository
from app.schemas.domain import (
    DomainVerificationRecord,
    DomainVerificationStatus,
    DomainVerificationTicket,
)

from .ssrf_client import SsrfBlockedError, SsrfSafeClient, TooManyRedirectsError, loopback_allowed

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.config import Settings

VERIFICATION_PATH = "/.well-known/launchaudit-verification.txt"
TOKEN_PREFIX = "launchaudit-verify-"  # noqa: S105 - a label, not a secret
# How long a token that has never verified is accepted before a new
# request replaces it. A verified token does not expire.
PENDING_TOKEN_TTL = timedelta(days=7)
# The token file is a single line; anything bigger is not a token file.
_MAX_FILE_CHARS = 4096


class DomainNotVerifiedError(RuntimeError):
    """Raised when live checks are asked to run on an unverified domain."""


def _is_local_host(host: str) -> bool:
    """localhost names and loopback/private IP literals (no DNS lookup)."""
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def verification_host(url: str) -> str | None:
    """The normalized host of an http(s) URL (lowercase, IDNA, no trailing
    dot), or None when the URL has no usable host."""
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, UnicodeError, TypeError):
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    host = parsed.raw_host.decode("ascii").lower().rstrip(".")
    return host or None


def verification_url_for_host(host: str) -> str:
    """The one HTTPS URL a host must serve its token at."""
    literal = f"[{host}]" if ":" in host else host
    return f"https://{literal}{VERIFICATION_PATH}"


def verification_url(url: str, *, allow_local: bool = False) -> str | None:
    """Where the token for `url`'s host is fetched from.

    Always https://<host>/.well-known/launchaudit-verification.txt. Only
    for local demo targets (loopback/private, with `allow_local`) are the
    URL's scheme and port kept, since a local dev server rarely has TLS.
    """
    host = verification_host(url)
    if host is None:
        return None
    if allow_local and _is_local_host(host):
        parsed = urlparse(url)
        literal = f"[{host}]" if ":" in host else host
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{literal}{port}{VERIFICATION_PATH}"
    return verification_url_for_host(host)


def _tokens_equal(candidate: str, token: str) -> bool:
    try:
        return hmac.compare_digest(candidate.encode(), token.encode())
    except (TypeError, UnicodeError):
        return False


def _token_file_matches(client: SsrfSafeClient, file_url: str, token: str) -> bool:
    try:
        response = client.get(file_url, follow_redirects=False)
    except (httpx.HTTPError, SsrfBlockedError, TooManyRedirectsError):
        return False
    if response.status_code != 200:
        return False
    text = response.text[:_MAX_FILE_CHARS]
    return any(_tokens_equal(line.strip(), token) for line in text.splitlines())


def verify_domain(
    url: str,
    token: str,
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> bool:
    """True when `url`'s host serves `token` at its well-known file URL.

    Never raises for network or SSRF problems: anything that cannot be
    verified is simply unverified. Pass `settings` when loopback/private
    targets should be reachable (local demos with
    allow_loopback_live_checks); without settings they stay blocked.
    `transport` is for tests.
    """
    if not url or not token:
        return False
    allow_loopback = loopback_allowed(settings) if settings is not None else False
    file_url = verification_url(url, allow_local=allow_loopback)
    if file_url is None:
        return False
    with SsrfSafeClient(allow_loopback, transport=transport) as client:
        return _token_file_matches(client, file_url, token)


# ----------------------------------------------------- server-issued tokens


def _now() -> datetime:
    return datetime.now(UTC)


def _is_usable(record: DomainVerificationRecord, now: datetime) -> bool:
    return record.verified_at is not None or record.expires_at > now


def _require_host(url: str) -> str:
    host = verification_host(url)
    if host is None:
        raise AppError("Enter a valid http(s) live URL.")
    return host


def _ticket(record: DomainVerificationRecord) -> DomainVerificationTicket:
    verified = record.verified_at is not None
    return DomainVerificationTicket(
        host=record.host,
        token=record.token,
        file_url=verification_url_for_host(record.host),
        expires_at=None if verified else record.expires_at,
        verified=verified,
    )


def issue_domain_token(
    session: Session, url: str, owner: str | None, *, now: datetime | None = None
) -> DomainVerificationTicket:
    """Return the caller's token for `url`'s host, creating one if needed.

    An existing token is reused while it is usable (verified, or not yet
    expired), so asking again never breaks a file already being served.
    An expired, never-verified token is replaced with a fresh one.
    """
    host = _require_host(url)
    now = now or _now()
    repository = DomainVerificationRepository(session)
    record = repository.find(host, owner)
    if record is not None and _is_usable(record, now):
        return _ticket(record)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    expires_at = now + PENDING_TOKEN_TTL
    if record is None:
        record = repository.create(
            host=host, owner=owner, token=token, created_at=now, expires_at=expires_at
        )
    else:
        replaced = repository.replace_token(
            record.id, token=token, created_at=now, expires_at=expires_at
        )
        record = replaced if replaced is not None else record
    return _ticket(record)


def stored_domain_token(
    session: Session, url: str | None, owner: str | None, *, now: datetime | None = None
) -> str | None:
    """The usable server-issued token for `url`'s host and `owner`, if any.

    This is what a run verifies with; the run re-fetches the file, so a
    removed file unverifies the domain even for a verified token.
    """
    if not url:
        return None
    host = verification_host(url)
    if host is None:
        return None
    record = DomainVerificationRepository(session).find(host, owner)
    if record is None or not _is_usable(record, now or _now()):
        return None
    return record.token


def check_domain_token(
    session: Session,
    settings: Settings,
    url: str,
    owner: str | None,
    *,
    transport: httpx.BaseTransport | None = None,
) -> DomainVerificationStatus:
    """Fetch the host's token file now and record the outcome."""
    host = _require_host(url)
    file_url = verification_url_for_host(host)
    repository = DomainVerificationRepository(session)
    record = repository.find(host, owner)
    now = _now()
    if record is None or not _is_usable(record, now):
        return DomainVerificationStatus(host=host, file_url=file_url, verified=False)
    if verify_domain(url, record.token, settings, transport=transport):
        updated = repository.set_verified(record.id, now)
        verified_at = updated.verified_at if updated is not None else now
        return DomainVerificationStatus(
            host=host, file_url=file_url, verified=True, verified_at=verified_at
        )
    if record.verified_at is not None:
        # The file is gone or changed: back to pending, with a fresh
        # expiry window so the owner can put it back.
        repository.set_verified(record.id, None)
        repository.replace_token(
            record.id,
            token=record.token,
            created_at=record.created_at,
            expires_at=now + PENDING_TOKEN_TTL,
        )
    return DomainVerificationStatus(host=host, file_url=file_url, verified=False)
