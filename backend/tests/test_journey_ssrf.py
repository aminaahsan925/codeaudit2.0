"""Journey browser SSRF hardening: DNS pinning, service workers, WebSockets.

The launch arguments, context options and route handlers are unit-tested
with fake browser objects, so most tests launch nothing. One test drives
real Chromium (skipped when it is not installed) to prove the pin works:
the target name does not exist in DNS, so the page only loads because
Chromium used the pinned address.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from live_test_server import LiveTestServer

from app.core.config import Settings
from app.services.journeys import (
    JourneyCredentials,
    JourneyStepStatus,
    JourneyTargetBlockedError,
    run_journey,
)
from app.services.journeys import runner as journey_runner
from app.services.journeys.runner import (
    CONTEXT_OPTIONS,
    JourneyTarget,
    _check_target_allowed,
    _guarded_page,
    host_resolver_rules,
    launch_args,
)
from app.services.live import ssrf_client

TEST_PASSWORD = "TestPass123"  # noqa: S105 - throwaway journey account
PUBLIC_IP = "93.184.216.34"


def _resolve_with(answers: dict[str, list[str]], calls: list[str] | None = None):
    def fake_resolve(host: str, port: int) -> list[str]:
        if calls is not None:
            calls.append(host)
        if host not in answers:
            raise OSError(f"no DNS answer for {host}")
        return answers[host]

    return fake_resolve


# ------------------------------------------------------------ target + pin


def test_target_is_pinned_to_a_validated_public_address(settings_factory, monkeypatch) -> None:
    monkeypatch.setattr(
        ssrf_client,
        "resolve_host",
        _resolve_with({"shop.example.com": ["2606:2800:220:1::1", PUBLIC_IP]}),
    )

    target = _check_target_allowed("https://Shop.Example.com./checkout", settings_factory())

    assert target == JourneyTarget(host="shop.example.com", pinned_ip=PUBLIC_IP)


def test_ipv6_only_target_is_pinned_with_brackets(settings_factory, monkeypatch) -> None:
    monkeypatch.setattr(
        ssrf_client, "resolve_host", _resolve_with({"shop.example.com": ["2606:2800:220:1::1"]})
    )

    target = _check_target_allowed("https://shop.example.com", settings_factory())

    assert host_resolver_rules(target) == (
        "MAP shop.example.com [2606:2800:220:1::1], MAP shop.example.com. [2606:2800:220:1::1]"
    )


@pytest.mark.parametrize("answers", [["10.0.0.5"], [PUBLIC_IP, "192.168.1.9"], ["127.0.0.1"]])
def test_target_resolving_to_any_private_address_is_rejected(
    settings_factory, monkeypatch, answers: list[str]
) -> None:
    monkeypatch.setattr(ssrf_client, "resolve_host", _resolve_with({"shop.example.com": answers}))

    with pytest.raises(JourneyTargetBlockedError):
        _check_target_allowed("https://shop.example.com", settings_factory())


def test_non_ascii_target_host_is_rejected_since_it_cannot_be_pinned(
    settings_factory, monkeypatch
) -> None:
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: [PUBLIC_IP])

    with pytest.raises(JourneyTargetBlockedError, match="ASCII"):
        _check_target_allowed("https://bücher.example.com", settings_factory())


def test_ip_literal_target_needs_no_pin(settings_factory) -> None:
    settings = settings_factory(allow_loopback_live_checks=True)

    target = _check_target_allowed("http://127.0.0.1:8001", settings)

    assert target == JourneyTarget(host="127.0.0.1", pinned_ip=None)
    assert host_resolver_rules(target) is None
    assert not any(arg.startswith("--host-resolver-rules") for arg in launch_args(target))


def test_launch_args_pin_the_target_and_keep_the_proxy_off() -> None:
    args = launch_args(JourneyTarget(host="shop.example.com", pinned_ip=PUBLIC_IP))

    assert "--no-proxy-server" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert (
        f"--host-resolver-rules=MAP shop.example.com {PUBLIC_IP}, MAP shop.example.com. {PUBLIC_IP}"
    ) in args


def test_launch_uses_the_launch_args(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    class _Chromium:
        def launch(self, **kwargs: Any) -> str:
            seen.update(kwargs)
            return "browser"

    class _Playwright:
        chromium = _Chromium()

    target = JourneyTarget(host="shop.example.com", pinned_ip=PUBLIC_IP)

    assert journey_runner._launch(_Playwright(), target) == "browser"  # type: ignore[arg-type]
    assert seen == {"headless": True, "args": launch_args(target)}


# -------------------------------------------------------- context + routes


class _FakeRoute:
    def __init__(self) -> None:
        self.outcome: str | None = None

    def continue_(self) -> None:
        self.outcome = "continue"

    def abort(self) -> None:
        self.outcome = "abort"


class _FakeRequest:
    def __init__(self, url: str) -> None:
        self.url = url


class _FakeWebSocket:
    def __init__(self) -> None:
        self.closed = False
        self.connected = False

    def close(self, **_kwargs: Any) -> None:
        self.closed = True

    def connect_to_server(self) -> None:  # pragma: no cover - must never be called
        self.connected = True


class _FakeContext:
    def __init__(self, options: dict[str, Any]) -> None:
        self.options = options
        self.routes: list[tuple[Any, Any]] = []
        self.ws_routes: list[tuple[Any, Any]] = []
        self.pages = 0

    def route(self, pattern: Any, handler: Any) -> None:
        self.routes.append((pattern, handler))

    def route_web_socket(self, pattern: Any, handler: Any) -> None:
        self.ws_routes.append((pattern, handler))

    def new_page(self) -> str:
        assert self.routes and self.ws_routes, "guards must be set before the page exists"
        self.pages += 1
        return "page"


class _FakeBrowser:
    def __init__(self) -> None:
        self.contexts: list[_FakeContext] = []

    def new_context(self, **options: Any) -> _FakeContext:
        context = _FakeContext(options)
        self.contexts.append(context)
        return context

    def new_page(self) -> None:  # pragma: no cover - pages come from the context
        raise AssertionError("pages must be created on the guarded context")


def _guarded(settings: Settings) -> tuple[_FakeContext, Any]:
    browser = _FakeBrowser()
    target = JourneyTarget(host="shop.example.com", pinned_ip=PUBLIC_IP)
    assert _guarded_page(browser, settings, target) == "page"  # type: ignore[arg-type]
    (context,) = browser.contexts
    ((pattern, handler),) = context.routes
    assert pattern == "**/*"
    return context, handler


def _route(handler: Any, url: str) -> str | None:
    route = _FakeRoute()
    handler(route, _FakeRequest(url))
    return route.outcome


def test_context_blocks_service_workers_and_downloads(settings_factory) -> None:
    context, _handler = _guarded(settings_factory())

    assert CONTEXT_OPTIONS == {"service_workers": "block", "accept_downloads": False}
    assert context.options == CONTEXT_OPTIONS
    assert context.pages == 1


def test_every_websocket_is_closed_without_connecting(settings_factory) -> None:
    context, _handler = _guarded(settings_factory())
    ((matcher, ws_handler),) = context.ws_routes

    for url in ("ws://10.0.0.5/", "wss://shop.example.com/live", "ws://169.254.169.254/"):
        assert matcher(url) is True
    ws = _FakeWebSocket()
    ws_handler(ws)

    assert ws.closed is True
    assert ws.connected is False


def test_request_routing_pins_target_and_rejects_private_hosts(
    settings_factory, monkeypatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        ssrf_client,
        "resolve_host",
        _resolve_with(
            {
                # The target rebinding now must not matter: it is pinned.
                "shop.example.com": ["10.0.0.5"],
                "cdn.example.net": [PUBLIC_IP],
                "rebind.example.org": [PUBLIC_IP, "192.168.1.9"],
                "metadata.example.org": ["169.254.169.254"],
            },
            calls,
        ),
    )
    _context, handler = _guarded(settings_factory())

    assert _route(handler, "https://shop.example.com/checkout") == "continue"
    assert _route(handler, "https://cdn.example.net/app.js") == "continue"
    assert _route(handler, "https://rebind.example.org/x") == "abort"
    assert _route(handler, "http://metadata.example.org/latest/") == "abort"
    assert _route(handler, "http://10.0.0.5/admin") == "abort"
    assert _route(handler, "http://[::1]:8080/") == "abort"
    assert _route(handler, "file:///etc/passwd") == "abort"
    assert _route(handler, "https://unresolvable.example/") == "abort"
    assert "shop.example.com" not in calls, "the pinned target is never looked up again"
    # One lookup per other host for the whole journey.
    assert _route(handler, "https://cdn.example.net/other.css") == "continue"
    assert calls.count("cdn.example.net") == 1


# ------------------------------------------------------------ real browser


def _chromium_available() -> bool:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
    except PlaywrightError:
        return False
    return True


def test_real_browser_uses_the_pinned_address(settings_factory, tmp_path, monkeypatch) -> None:
    """The target name has no DNS record; the page loads only via the pin."""
    if not _chromium_available():
        pytest.skip("Chromium is not installed for Playwright")
    host = "pinned-shop.launchaudit.invalid"
    monkeypatch.setattr(ssrf_client, "resolve_host", _resolve_with({host: ["127.0.0.1"]}))
    settings = settings_factory(allow_loopback_live_checks=True)
    credentials = JourneyCredentials(email="journey@launchaudit.local", password=TEST_PASSWORD)

    with LiveTestServer() as server:  # every path answers 404
        port = server.url.rsplit(":", 1)[1]
        result = run_journey(
            f"http://{host}:{port}", credentials, Path(tmp_path / "artifacts"), settings
        )

    # A 404 from the server proves Chromium reached it through the pin; a
    # DNS failure would have failed the step instead.
    assert result.skipped_reason == journey_runner.NO_SIGNUP_NOTE
    assert [step.status for step in result.steps] == [JourneyStepStatus.SKIPPED] * 4
