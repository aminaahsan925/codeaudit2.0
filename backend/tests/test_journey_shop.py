"""The journey is explicitly a shop journey, and says so when it cannot apply.

Unit tests use a fake page; one test drives real Chromium against a local
server with no /signup page and skips when Chromium cannot launch.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from live_test_server import LiveTestServer

from app.services.journeys import (
    JOURNEY_DESCRIPTION,
    JOURNEY_NAME,
    JourneyCredentials,
    JourneyResult,
    JourneyStepStatus,
    run_journey,
)
from app.services.journeys import runner as journey_runner

# Test-only password for a throwaway journey account; not a real secret.
TEST_PASSWORD = "TestPass123"  # noqa: S105


class _FakePage:
    def __init__(self, status: int | None) -> None:
        self.status = status
        self.visited: list[str] = []
        self.url = "about:blank"

    def goto(self, url: str, timeout: int):
        self.visited.append(url)
        self.url = url
        return None if self.status is None else SimpleNamespace(status=self.status)

    def screenshot(self, path: str) -> None:
        Path(path).write_bytes(b"\x89PNG")


def test_journey_is_labelled_as_a_shop_journey() -> None:
    assert JOURNEY_NAME == "Shop journey"
    assert JOURNEY_DESCRIPTION == "shop journey: sign up, log in, add to cart, checkout"
    result = JourneyResult()
    assert result.name == JOURNEY_NAME
    assert result.description == JOURNEY_DESCRIPTION
    assert result.skipped_reason is None
    assert journey_runner.SIGNUP_PATH == "/signup"


@pytest.mark.parametrize("status", [404, 410])
def test_missing_signup_page_is_not_applicable(status: int) -> None:
    page = _FakePage(status)
    with pytest.raises(journey_runner.JourneyNotApplicableError) as exc_info:
        journey_runner._step_signup(page, "https://shop.example", "a@b.c", "pw", 1000)
    assert page.visited == ["https://shop.example/signup"]
    assert "/signup" in str(exc_info.value)
    assert JOURNEY_DESCRIPTION in str(exc_info.value)


def test_signup_without_form_fails_with_a_clear_hint(monkeypatch) -> None:
    def _no_field(*_args, **_kwargs):
        raise journey_runner.StepFailedError("Could not find the name field to fill in.")

    monkeypatch.setattr(journey_runner, "_wait_loaded", lambda *_a, **_k: None)
    monkeypatch.setattr(journey_runner, "_fill_field", _no_field)
    with pytest.raises(journey_runner.StepFailedError) as exc_info:
        journey_runner._step_signup(_FakePage(200), "https://shop.example", "a@b.c", "pw", 1000)
    message = str(exc_info.value)
    assert "Could not find the name field" in message
    assert journey_runner.SIGNUP_FORM_HINT in message


def test_failure_finding_names_the_shop_journey() -> None:
    finding = journey_runner._finding_for_failure("Log in", "step-02-login.png", "Nope.")
    assert finding.evidence.notes is not None
    assert finding.evidence.notes.startswith(f"{JOURNEY_NAME} ({JOURNEY_DESCRIPTION}).")
    assert "Step: Log in." in finding.evidence.notes


def test_screenshot_goes_through_storage_and_creates_dir(tmp_path) -> None:
    run_dir = tmp_path / "artifacts" / "run"
    page = _FakePage(200)
    assert journey_runner._screenshot(page, run_dir, "step-01-signup.png") == "step-01-signup.png"
    assert (run_dir / "step-01-signup.png").is_file()
    # Anything that is not a step screenshot name is refused.
    assert journey_runner._screenshot(page, run_dir, "upload.zip") is None
    assert not (run_dir / "upload.zip").exists()


def test_real_browser_app_without_signup_is_skipped(settings_factory, tmp_path) -> None:
    """No /signup: every step skipped with the note, no finding, proof saved."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
    except PlaywrightError:
        pytest.skip("Chromium is not installed for Playwright")

    settings = settings_factory(allow_loopback_live_checks=True)
    artifact_dir = tmp_path / "artifacts" / "run"
    credentials = JourneyCredentials(email="journey@launchaudit.local", password=TEST_PASSWORD)
    with LiveTestServer() as server:  # every path answers 404
        result = run_journey(server.url, credentials, artifact_dir, settings)

    assert result.findings == []
    assert result.skipped_reason == journey_runner.NO_SIGNUP_NOTE
    assert [step.status for step in result.steps] == [JourneyStepStatus.SKIPPED] * 4
    assert result.steps[0].error == journey_runner.NO_SIGNUP_NOTE
    assert all(step.error == journey_runner.NOT_A_SHOP_SKIPPED_DETAIL for step in result.steps[1:])
    assert result.steps[0].screenshot == "step-01-signup.png"
    assert (artifact_dir / "step-01-signup.png").is_file()
