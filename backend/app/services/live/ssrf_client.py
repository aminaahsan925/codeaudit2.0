"""SSRF-safe HTTP client for live checks.

Every request target is validated before it is fetched: the hostname is
resolved once, every resolved address must be globally routable (unless
loopback and private targets are explicitly allowed for local demos,
never in production), and the connection is then made to the validated
address itself. The client never asks DNS again at connect time, so a
hostname that answers with a public address for the check and a private
one for the connection (DNS rebinding) cannot reach an internal service.

Pinning keeps the request URL unchanged: the Host header, TLS SNI and
certificate verification all use the original hostname; only the TCP
connect goes to the pinned address (see `_PinnedBackend`).

Redirects are followed manually so each redirect target is resolved,
validated and pinned the same way instead of being followed blindly.

Blocked always: cloud metadata addresses, link-local, multicast,
unspecified, reserved, shared address space (CGNAT 100.64.0.0/10) and
anything else that is not `is_global`. IPv4 addresses embedded in IPv6
(mapped, 6to4, NAT64) are judged by the embedded address.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import httpcore
import httpx

if TYPE_CHECKING:
    from app.core.config import Settings

TIMEOUT_SECONDS = 10.0
MAX_REDIRECTS = 5

# Largest response body the client will read. A malicious target can
# otherwise return a multi-gigabyte body and exhaust server memory;
# callers only ever need the first bytes (evidence is truncated to 500
# chars), so anything past this is dropped, not buffered.
MAX_BODY_BYTES = 5 * 1024 * 1024

# Cloud metadata endpoints. 169.254.169.254 is the AWS/GCP/Azure address;
# 100.100.100.100 is Alibaba Cloud's. Both stay blocked unconditionally.
METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("100.100.100.100"),
    }
)

# NAT64 well-known prefix: the last 32 bits are an IPv4 address.
_NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class SsrfBlockedError(ValueError):
    """Raised when a live-check target is not a safe public URL."""


class TooManyRedirectsError(RuntimeError):
    """Raised when a request exceeds the redirect limit."""


def loopback_allowed(settings: Settings) -> bool:
    """True only when loopback/private live checks are enabled outside production."""
    return bool(getattr(settings, "allow_loopback_live_checks", False)) and (
        settings.environment != "production"
    )


def resolve_host(hostname: str, port: int) -> list[str]:
    """Resolve a hostname to its addresses (all answers, deduplicated).

    Kept as a module-level function so tests can substitute it without
    touching the network. This is the only DNS lookup the client makes.
    """
    infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _embedded_ipv4(ip: IPAddress) -> IPAddress:
    """The IPv4 address an IPv6 address carries, if any; else `ip` itself."""
    if not isinstance(ip, ipaddress.IPv6Address):
        return ip
    if ip.ipv4_mapped is not None:  # ::ffff:127.0.0.1 is 127.0.0.1
        return ip.ipv4_mapped
    if ip.sixtofour is not None:  # 2002:7f00:1:: is 127.0.0.1
        return ip.sixtofour
    if ip in _NAT64_PREFIX:  # 64:ff9b::7f00:1 is 127.0.0.1
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _check_ip(ip: IPAddress, *, allow_loopback: bool) -> None:
    """Raise SsrfBlockedError unless this address is safe to contact."""
    ip = _embedded_ipv4(ip)
    if ip in METADATA_IPS:
        raise SsrfBlockedError(f"address {ip} is a cloud metadata endpoint")
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise SsrfBlockedError(f"address {ip} is not a public address")
    if ip.is_loopback or ip.is_private:
        # Local demos only: loopback, and private ranges that are not also
        # reserved (broadcast and friends stay blocked).
        if allow_loopback and (ip.is_loopback or not ip.is_reserved):
            return
        raise SsrfBlockedError(
            f"address {ip} is loopback or private; "
            "loopback/private targets need allow_loopback_live_checks "
            "outside production"
        )
    if ip.is_reserved or not ip.is_global:
        # Covers CGNAT 100.64.0.0/10 and every other special-purpose range.
        raise SsrfBlockedError(f"address {ip} is not a public address")


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def assert_url_allowed(url: str, *, allow_loopback: bool) -> list[str]:
    """Validate a live-check target URL, raising SsrfBlockedError if unsafe.

    The scheme must be http or https, the host must resolve, and every
    resolved address must be public (or loopback/private when explicitly
    allowed). Unresolvable hosts are blocked: an address that cannot be
    checked cannot be trusted.

    Returns the validated addresses (the literal itself for an IP-literal
    host). Callers that connect must use one of these addresses rather
    than resolving the name again.
    """
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise SsrfBlockedError(f"target {url!r} is not a valid URL") from exc
    if parsed.scheme not in ("http", "https"):
        raise SsrfBlockedError(f"target {url!r} must use http or https")
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise SsrfBlockedError(f"target {url!r} has no hostname")
    try:
        port = parsed.port or _default_port(parsed.scheme)
    except ValueError as exc:
        raise SsrfBlockedError(f"target {url!r} has an invalid port") from exc
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        _check_ip(literal, allow_loopback=allow_loopback)
        return [str(literal)]
    try:
        answers = resolve_host(host, port)
    except (socket.gaierror, OSError, UnicodeError) as exc:
        raise SsrfBlockedError(f"target {url!r}: could not resolve {host}") from exc
    addresses: list[str] = []
    for answer in answers:
        try:
            ip = ipaddress.ip_address(answer.split("%", 1)[0])
        except ValueError:
            continue
        _check_ip(ip, allow_loopback=allow_loopback)
        addresses.append(str(ip))
    if not addresses:
        raise SsrfBlockedError(f"target {url!r}: could not resolve {host}")
    return addresses


def _connect_key(url: str) -> str:
    """The host name httpcore will ask the network backend to connect to."""
    try:
        raw_host = httpx.URL(url).raw_host
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise SsrfBlockedError(f"target {url!r} is not a valid URL") from exc
    return raw_host.decode("ascii").lower()


class _PinnedBackend(httpcore.NetworkBackend):
    """Connects only to addresses the client validated for each host.

    httpcore passes the URL's host here; the backend swaps it for the
    pinned address. A host with no pin is refused, so nothing reaches the
    network without validation. TLS still runs against the original host
    name (httpcore sets server_hostname from the URL), so SNI and
    certificate checks are unchanged.
    """

    def __init__(self, pins: dict[str, str], inner: httpcore.NetworkBackend | None = None) -> None:
        self._pins = pins
        self._inner = inner if inner is not None else httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        address = self._pins.get(host.lower())
        if address is None:
            raise httpcore.ConnectError(f"refusing to connect to unvalidated host {host!r}")
        return self._inner.connect_tcp(
            address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("unix sockets are not allowed")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class _PinnedTransport(httpx.HTTPTransport):
    """httpx's default transport, with DNS pinned by `_PinnedBackend`."""

    def __init__(
        self, pins: dict[str, str], network_backend: httpcore.NetworkBackend | None = None
    ) -> None:
        super().__init__(trust_env=False)
        self._pool.close()
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=_PinnedBackend(pins, network_backend),
        )


class SsrfSafeClient:
    """An httpx client that validates and pins every URL (and redirect) first.

    Redirects are followed manually, at most MAX_REDIRECTS times, with the
    target re-validated and re-pinned before each hop. Each request times
    out after TIMEOUT_SECONDS. Proxy environment variables are ignored:
    live checks always go direct.

    `transport` replaces the network layer entirely (tests use
    httpx.MockTransport); validation still runs first. `network_backend`
    keeps the pinned transport but swaps the raw socket layer (tests).
    """

    def __init__(
        self,
        allow_loopback: bool = False,
        *,
        transport: httpx.BaseTransport | None = None,
        network_backend: httpcore.NetworkBackend | None = None,
    ) -> None:
        self._allow_loopback = allow_loopback
        self._pins: dict[str, str] = {}
        self._client = httpx.Client(
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            transport=transport
            if transport is not None
            else _PinnedTransport(self._pins, network_backend),
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> SsrfSafeClient:
        return cls(loopback_allowed(settings), transport=transport)

    def __enter__(self) -> SsrfSafeClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        return self.request("GET", url, headers=headers, follow_redirects=follow_redirects)

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        return self.request(
            "POST", url, headers=headers, data=data, follow_redirects=follow_redirects
        )

    def _validate_and_pin(self, url: str) -> None:
        """Resolve and validate `url` once, then pin its host to that address."""
        addresses = assert_url_allowed(url, allow_loopback=self._allow_loopback)
        self._pins[_connect_key(url)] = addresses[0]

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Fetch one URL, reading at most MAX_BODY_BYTES of the response.

        The returned response keeps the real status code, headers, and
        request, so redirect handling works on it exactly as before; only
        the body is truncated when the target sends more than the cap.
        """
        with self._client.stream(method, url, headers=headers, data=data) as response:
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                remaining = MAX_BODY_BYTES - len(body)
                if remaining <= 0:
                    break
                body += chunk[:remaining]
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=bytes(body),
                request=response.request,
            )

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        """Send a request, validating and pinning the URL and each redirect."""
        self._validate_and_pin(url)
        response = self._fetch(method, url, headers=headers, data=data)
        redirects = 0
        while (
            follow_redirects
            and response.status_code in _REDIRECT_STATUSES
            and "location" in response.headers
        ):
            if redirects >= MAX_REDIRECTS:
                raise TooManyRedirectsError(f"stopped after {MAX_REDIRECTS} redirects from {url}")
            next_url = urljoin(str(response.url), response.headers["location"])
            self._validate_and_pin(next_url)
            if response.status_code in (301, 302, 303):
                # Browsers turn these into GETs; a POST body must not leak
                # to the redirect target.
                method, data = "GET", None
            response = self._fetch(method, next_url, headers=headers, data=data)
            redirects += 1
        return response
