"""AI review: placeholder/test-value guard, review cap, time budget, model.

All provider calls go through httpx.MockTransport; no test touches the
network. Snippets are masked the way the scanner masks them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.schemas.finding import (
    AIVerdict,
    AIVerdictLabel,
    Confidence,
    Finding,
    FindingCategory,
    FindingEngine,
    Severity,
)
from app.services.ai import review as review_module
from app.services.ai import review_findings
from app.services.ai.rules import (
    MARKER_REASON,
    PLACEHOLDER_REASON,
    RULE_REVIEWS,
    TEST_PATH_KEY_NOTE,
    TEST_PATH_REASON,
    noise_review,
    rule_based_review,
)

SNIPPET = 'API_KEY = "abcd****"'
GEMINI_KEY = "unit-gemini-key"
GROQ_KEY = "unit-groq-key"


def make_finding(**overrides: Any) -> Finding:
    values: dict[str, Any] = {
        "id": uuid4(),
        "rule_id": "SECRET_GENERIC",
        "engine": FindingEngine.NATIVE,
        "category": FindingCategory.SECRETS,
        "severity": Severity.CRITICAL,
        "confidence": Confidence.MEDIUM,
        "title": "Secret value in code",
        "file": "app.py",
        "start_line": 3,
        "snippet": SNIPPET,
        "fix_guidance": "## Why it matters\n\nx\n\n## How to fix\n\ny\n",
    }
    values.update(overrides)
    return Finding(**values)


def _gemini_body(snippet: str, verdict: str = "confirmed") -> dict[str, Any]:
    payload = {
        "verdict": verdict,
        "explanation": "Model says so.",
        "fixed_snippet": "API_KEY = os.environ['API_KEY']",
        "quote": snippet,
    }
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]}


def _install(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    calls: list[httpx.Request] = []
    real_client = httpx.Client

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording)
    monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: real_client(transport=transport))
    return calls


def _confirming(request: httpx.Request) -> httpx.Response:
    """Gemini mock that "confirms" whatever snippet it was sent."""
    prompt = json.loads(request.content)["contents"][0]["parts"][0]["text"]
    snippet = prompt.split("Code snippet:\n", 1)[1]
    return httpx.Response(200, json=_gemini_body(snippet))


# --- Placeholder / test-value guard ---------------------------------------


@pytest.mark.parametrize(
    "snippet",
    [
        'password = "fake****"  # noqa: S106 - fake test account',
        'TEST_API_KEY = "abcd****"',
        'api_key = "dumm****"',
        'API_TOKEN = "samp****"',
        'API_KEY = "chan****"  # changeme',
        'SECRET = "xxxx****"',
        'STRIPE_KEY = "sk_l••••"',
        'API_KEY = "your****"  # example value',
    ],
)
def test_placeholder_secrets_are_never_confirmed(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings], snippet: str
) -> None:
    calls = _install(monkeypatch, _confirming)
    finding = make_finding(snippet=snippet)
    review_findings([finding], settings_factory(gemini_api_key=GEMINI_KEY))
    assert finding.ai_verdict is not None
    assert finding.ai_verdict.verdict == AIVerdictLabel.LIKELY_FALSE_POSITIVE
    assert finding.ai_verdict.reason in {PLACEHOLDER_REASON, MARKER_REASON}
    # Obvious noise never costs a model call.
    assert calls == []


def test_secret_in_test_path_is_likely_false_positive(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    calls = _install(monkeypatch, _confirming)
    finding = make_finding(file="backend/tests/test_auth.py")
    review_findings([finding], settings_factory(gemini_api_key=GEMINI_KEY))
    assert finding.ai_verdict is not None
    assert finding.ai_verdict.verdict == AIVerdictLabel.LIKELY_FALSE_POSITIVE
    assert finding.ai_verdict.reason == TEST_PATH_KEY_NOTE
    assert calls == []


def test_non_secret_in_test_path_needs_review() -> None:
    finding = make_finding(
        rule_id="SQL_INJECTION",
        category=FindingCategory.INJECTION,
        file="examples/app.py",
        snippet='cursor.execute(f"SELECT * FROM t WHERE id={x}")',
    )
    verdict, fixed = rule_based_review(finding)
    assert verdict.verdict == AIVerdictLabel.NEEDS_REVIEW
    assert verdict.reason == TEST_PATH_REASON
    assert fixed is None


def test_rule_based_fallback_applies_the_guard(
    settings_factory: Callable[..., Settings],
) -> None:
    finding = make_finding(snippet='DB_PASSWORD = "test****"')
    review_findings([finding], settings_factory())
    assert finding.ai_verdict is not None
    assert finding.ai_verdict.verdict == AIVerdictLabel.LIKELY_FALSE_POSITIVE
    # No "Suggested fix" block for a value that is not a real secret.
    assert "## Suggested fix" not in (finding.fix_guidance or "")


def test_noqa_on_a_non_secret_finding_is_not_noise() -> None:
    finding = make_finding(
        rule_id="DEBUG_MODE",
        category=FindingCategory.CONFIG,
        severity=Severity.LOW,
        snippet="DEBUG = True  # noqa: S105",
    )
    assert noise_review(finding) is None


def test_real_looking_secret_is_still_confirmed(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    calls = _install(monkeypatch, _confirming)
    finding = make_finding()
    review_findings([finding], settings_factory(gemini_api_key=GEMINI_KEY))
    assert finding.ai_verdict is not None
    assert finding.ai_verdict.verdict == AIVerdictLabel.CONFIRMED
    assert finding.ai_verdict.reason == "Model says so."
    assert len(calls) == 1
    assert RULE_REVIEWS["SECRET_GENERIC"].verdict == AIVerdictLabel.CONFIRMED


def test_guard_runs_after_the_model_path(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    """Even if a review path "confirms" noise, the final guard downgrades it."""

    def _confirm_anyway(finding: Finding, *args: Any) -> None:
        finding.ai_verdict = AIVerdict(
            verdict=AIVerdictLabel.CONFIRMED, reason="Confirmed.", quoted_code=""
        )

    monkeypatch.setattr(review_module, "_review_one", _confirm_anyway)
    noisy = make_finding(file="fixtures/demo/app.py")
    real = make_finding()
    review_findings([noisy, real], settings_factory())
    assert noisy.ai_verdict is not None
    assert noisy.ai_verdict.verdict == AIVerdictLabel.LIKELY_FALSE_POSITIVE
    assert real.ai_verdict is not None
    assert real.ai_verdict.verdict == AIVerdictLabel.CONFIRMED


def test_model_false_positive_verdict_is_kept(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    def _fp(finding: Finding, *args: Any) -> None:
        finding.ai_verdict = AIVerdict(
            verdict=AIVerdictLabel.LIKELY_FALSE_POSITIVE, reason="Model FP.", quoted_code=""
        )

    monkeypatch.setattr(review_module, "_review_one", _fp)
    finding = make_finding(file="tests/test_x.py")
    review_findings([finding], settings_factory())
    assert finding.ai_verdict is not None
    assert finding.ai_verdict.reason == "Model FP."


# --- Limits ---------------------------------------------------------------


def test_review_is_capped_to_the_highest_severity_findings(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    monkeypatch.setattr(review_module, "MAX_AI_REVIEWED_FINDINGS", 3)
    calls = _install(monkeypatch, _confirming)
    low = [
        make_finding(
            rule_id="DEBUG_MODE",
            category=FindingCategory.CONFIG,
            severity=Severity.LOW,
            snippet=f"DEBUG_{i} = True",
        )
        for i in range(4)
    ]
    critical = [make_finding(snippet=f'API_KEY_{i} = "abcd****"') for i in range(2)]
    findings = low + critical
    review_findings(findings, settings_factory(gemini_api_key=GEMINI_KEY))
    assert len(calls) == 3
    # Both criticals and the first low finding went to the model.
    assert [f.ai_verdict.reason for f in critical if f.ai_verdict] == ["Model says so."] * 2
    assert low[0].ai_verdict is not None and low[0].ai_verdict.reason == "Model says so."
    # The rest keep the engine (rule-based) verdict.
    for finding in low[1:]:
        assert finding.ai_verdict is not None
        assert finding.ai_verdict.reason == RULE_REVIEWS["DEBUG_MODE"].reason


def test_default_cap_is_thirty() -> None:
    assert review_module.MAX_AI_REVIEWED_FINDINGS == 30


def test_time_budget_stops_model_calls(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    now = [1000.0]
    monkeypatch.setattr(review_module, "_clock", lambda: now[0])
    monkeypatch.setattr(review_module, "AI_REVIEW_BUDGET_SECONDS", 60.0)

    def _slow(request: httpx.Request) -> httpx.Response:
        now[0] += 28.0  # each call takes 28 "seconds"
        return _confirming(request)

    calls = _install(monkeypatch, _slow)
    findings = [make_finding(snippet=f'API_KEY_{i} = "abcd****"') for i in range(6)]
    review_findings(findings, settings_factory(gemini_api_key=GEMINI_KEY))
    # t=0 and t=28 get full 10s timeouts; t=56 has 4s left; then it is spent.
    assert len(calls) == 3
    timeouts = [call.extensions["timeout"]["read"] for call in calls]
    assert timeouts[:2] == [review_module.TIMEOUT, review_module.TIMEOUT]
    assert timeouts[2] == pytest.approx(4.0)
    for finding in findings[3:]:
        assert finding.ai_verdict is not None
        assert finding.ai_verdict.reason == RULE_REVIEWS["SECRET_GENERIC"].reason


def test_failing_provider_is_dropped_after_repeated_failures(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    def _down(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(503, json={"error": "unavailable"})
        prompt = json.loads(request.content)["messages"][0]["content"]
        snippet = prompt.split("Code snippet:\n", 1)[1]
        payload = {"verdict": "confirmed", "explanation": "Groq.", "quote": snippet}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(payload)}}]}
        )

    calls = _install(monkeypatch, _down)
    findings = [make_finding(snippet=f'API_KEY_{i} = "abcd****"') for i in range(6)]
    review_findings(findings, settings_factory(gemini_api_key=GEMINI_KEY, groq_api_key=GROQ_KEY))
    gemini_calls = [c for c in calls if "generativelanguage" in str(c.url)]
    groq_calls = [c for c in calls if "api.groq.com" in str(c.url)]
    assert len(gemini_calls) == review_module.MAX_CONSECUTIVE_PROVIDER_FAILURES
    assert len(groq_calls) == 6
    assert all(f.ai_verdict is not None and f.ai_verdict.reason == "Groq." for f in findings)


# --- Model ----------------------------------------------------------------


def test_gemini_model_comes_from_the_constant_and_key_stays_out_of_the_url(
    monkeypatch: pytest.MonkeyPatch, settings_factory: Callable[..., Settings]
) -> None:
    monkeypatch.setattr(review_module, "GEMINI_MODEL", "gemini-unit-test-model")
    calls = _install(monkeypatch, _confirming)
    review_findings([make_finding()], settings_factory(gemini_api_key=GEMINI_KEY))
    assert len(calls) == 1
    url = str(calls[0].url)
    assert "/models/gemini-unit-test-model:generateContent" in url
    assert GEMINI_KEY not in url
    assert calls[0].headers["x-goog-api-key"] == GEMINI_KEY
