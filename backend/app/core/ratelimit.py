"""Database-backed rate limits for audit runs.

One limit for every caller: `settings.audit_rate_limit_per_hour` runs per
hour per key. The key identifies the caller the same way auth does (see
`app.api.deps.authenticate_optional`): a bearer session token first, then
the HttpOnly session cookie, both decoded with `verify_session_token`.
Signed-in callers are keyed by user id (`user:<id>`), so people sharing a
network each get their own limit; only true guests fall back to the
client IP (`ip:<address>`).

Guest client IP behind proxies: uvicorn runs without `--proxy-headers`, so
`request.client.host` is always the raw TCP peer (the nearest proxy). The
real client IP is read here from `X-Forwarded-For`. Every proxy appends the
address it received the connection from, so only the rightmost entries are
trustworthy; anything to the left of them was sent by the client and can be
spoofed. With `settings.trusted_proxy_hops = N` we take the entry N
positions from the right (N=1: the last entry). With N=0, or a header with
fewer than N entries, or an entry that is not an IP address, we fall back to
the raw peer.

Recommended for the deployed path (browser -> Vercel rewrite -> Azure
Container Apps ingress -> uvicorn): TRUSTED_PROXY_HOPS=2. Vercel overwrites
`X-Forwarded-For` with the client IP it sees (dropping whatever the browser
sent) and forwards it on the rewrite; the Azure ingress (Envoy) then appends
its peer, which is Vercel's egress IP. uvicorn therefore sees
`<client>, <vercel egress>`: hops=1 would key every guest by a shared Vercel
IP, hops=2 picks the real client. Caveat: hops=2 assumes all traffic comes
through Vercel. A caller hitting the Azure ingress directly controls the
second-from-right entry, so restrict ingress to Vercel or use hops=1 when
the API is called directly.

Demo users: every demo sign-in creates a fresh user, so a user key alone
would reset whenever the caller signs in again. Audits by a demo user are
therefore also counted against the client IP key (`ip:<address>`, the same
key guests use), and demo sign-in itself is limited per client IP
(`demo:ip:<address>`, `settings.demo_login_rate_limit_per_hour`).

Domain verification (token issue and check) is limited per caller with its
own keys (`domain-token:...`, `domain-check:...`): the user's subject when
signed in, else the client IP.

Counters live in the `rate_limit_counters` table, incremented with one
atomic upsert per attempt, so limits survive restarts and are shared by
every server instance using the same database. Windows are fixed: a
counter belongs to the current window and restarts when the window rolls
over. The limit value and the window size are unchanged from the old
in-memory limiter.
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import case, delete, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import RateLimitedError
from app.core.security import SESSION_COOKIE_NAME, Principal, verify_session_token
from app.models.rate_limit import RateLimitCounterModel

WINDOW_SECONDS = 3600


def _window_start(now: datetime) -> datetime:
    """Start of the fixed window containing `now`."""
    epoch = int(now.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % WINDOW_SECONDS), tz=UTC)


def _increment(session: Session, key: str, window_start: datetime) -> int:
    """Atomically add one hit for `key` in this window; return the new count.

    A single upsert statement does the work on Postgres and SQLite: insert
    a fresh counter, or, on key conflict, increment the existing counter
    when it belongs to this window and restart it when the window has
    rolled over. Other dialects fall back to a read-modify-write inside
    the transaction.
    """
    table = RateLimitCounterModel.__table__
    dialect = session.get_bind().dialect.name
    insert = {"postgresql": postgresql_insert, "sqlite": sqlite_insert}.get(dialect)
    if insert is not None:
        statement = insert(RateLimitCounterModel).values(
            key=key, window_start=window_start, count=1
        )
        statement = statement.on_conflict_do_update(
            index_elements=["key"],
            set_={
                "count": case(
                    (table.c.window_start == window_start, table.c.count + 1),
                    else_=1,
                ),
                "window_start": window_start,
            },
        )
        session.execute(statement)
        session.commit()
        count = session.execute(
            select(RateLimitCounterModel.count).where(RateLimitCounterModel.key == key)
        ).scalar_one()
        return int(count)

    row = session.get(RateLimitCounterModel, key)
    if row is None:
        session.add(RateLimitCounterModel(key=key, window_start=window_start, count=1))
        try:
            session.commit()
            return 1
        except IntegrityError:
            session.rollback()
            row = session.get(RateLimitCounterModel, key)
            if row is None:  # pragma: no cover - the conflicting row vanished
                raise
    if row.window_start != window_start:
        row.window_start = window_start
        row.count = 1
    else:
        row.count += 1
    session.commit()
    return int(row.count)


def check_and_record(session: Session, key: str, limit: int) -> bool:
    """Record a run attempt for `key`. True when allowed, False when over."""
    count = _increment(session, key, _window_start(datetime.now(UTC)))
    return count <= limit


def _user_id_from_request(request: Request, settings: Settings) -> UUID | None:
    """The signed-in user's id from the request, bearer token first, then
    the session cookie: the same order and the same decoding auth uses."""
    session_secret = settings.session_secret
    if session_secret is None:
        return None
    token: str | None = None
    authorization = request.headers.get("authorization")
    if authorization is not None and authorization.lower().startswith("bearer "):
        token = authorization[len("bearer ") :].strip() or None
    if token is None:
        token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    claims = verify_session_token(token, session_secret.get_secret_value())
    return claims.user_id if claims is not None else None


def client_ip(request: Request, trusted_proxy_hops: int) -> str:
    """The guest's IP: the `X-Forwarded-For` entry `trusted_proxy_hops`
    positions from the right, else the raw TCP peer.

    Only the rightmost entries were appended by our own proxies; leftmost
    entries are client-controlled, so they are never used. See the module
    docstring for the recommended hop count in production.
    """
    peer = request.client.host if request.client is not None else "unknown"
    if trusted_proxy_hops <= 0:
        return peer
    # Repeated headers are equivalent to one comma-joined header (RFC 9110).
    raw = ",".join(request.headers.getlist("x-forwarded-for"))
    entries = [entry.strip() for entry in raw.split(",") if entry.strip()]
    if len(entries) < trusted_proxy_hops:
        return peer
    candidate = entries[-trusted_proxy_hops]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


def rate_limit_key(
    request: Request,
    settings: Settings,
    principal: Principal | None,
    credentials: HTTPAuthorizationCredentials | None,
) -> str:
    """Rate-limit key: `user:<id>` for signed-in callers, `token:<token>`
    for the development token stub, `ip:<address>` for true guests."""
    user_id = principal.user_id if principal is not None else None
    if user_id is None:
        user_id = _user_id_from_request(request, settings)
    if user_id is not None:
        return f"user:{user_id}"
    if principal is not None and credentials is not None:
        return f"token:{credentials.credentials}"
    return f"ip:{client_ip(request, settings.trusted_proxy_hops)}"


def audit_rate_limit_keys(
    request: Request,
    settings: Settings,
    principal: Principal | None,
    credentials: HTTPAuthorizationCredentials | None,
) -> list[str]:
    """Every key an audit run counts against.

    The caller's own key (see `rate_limit_key`), plus the client IP key for
    demo users: a demo user is new on every demo sign-in, so their IP is the
    only identity that survives signing in again.
    """
    keys = [rate_limit_key(request, settings, principal, credentials)]
    if principal is not None and principal.demo:
        ip_key = f"ip:{client_ip(request, settings.trusted_proxy_hops)}"
        if ip_key not in keys:
            keys.append(ip_key)
    return keys


def enforce_audit_rate_limit(
    request: Request,
    settings: Settings,
    session: Session,
    principal: Principal | None,
    credentials: HTTPAuthorizationCredentials | None,
) -> None:
    """Raise RateLimitedError when the caller has used up their hourly runs.

    The attempt is recorded against every key (so no key can be skipped by
    an earlier rejection) and refused when any of them is over the limit."""
    keys = audit_rate_limit_keys(request, settings, principal, credentials)
    results = [check_and_record(session, key, settings.audit_rate_limit_per_hour) for key in keys]
    if not all(results):
        raise RateLimitedError("Too many audit runs. Try again later.")


def demo_login_key(ip: str) -> str:
    """Rate-limit key for demo sign-ins from one client IP."""
    return f"demo:ip:{ip}"


def enforce_demo_login_rate_limit(session: Session, settings: Settings, ip: str) -> None:
    """Raise RateLimitedError when this client IP has used up its demo sign-ins."""
    if not check_and_record(session, demo_login_key(ip), settings.demo_login_rate_limit_per_hour):
        raise RateLimitedError("Too many demo sign-ins. Try again later.")


DomainAction = Literal["token", "check"]


def domain_rate_limit_key(
    request: Request, settings: Settings, principal: Principal | None, action: DomainAction
) -> str:
    """`domain-<action>:user:<subject>` when signed in, else `...:ip:<address>`."""
    if principal is not None:
        caller = f"user:{principal.subject}"
    else:
        caller = f"ip:{client_ip(request, settings.trusted_proxy_hops)}"
    return f"domain-{action}:{caller}"


def enforce_domain_rate_limit(
    request: Request,
    settings: Settings,
    session: Session,
    principal: Principal | None,
    action: DomainAction,
) -> None:
    """Raise RateLimitedError when the caller has used up their hourly
    domain verification calls for `action` (token issue or check)."""
    limit = (
        settings.domain_token_rate_limit_per_hour
        if action == "token"
        else settings.domain_check_rate_limit_per_hour
    )
    key = domain_rate_limit_key(request, settings, principal, action)
    if not check_and_record(session, key, limit):
        raise RateLimitedError("Too many domain verification requests. Try again later.")


def reset(session: Session) -> None:
    """Clear all recorded hits (tests only)."""
    session.execute(delete(RateLimitCounterModel))
    session.commit()
