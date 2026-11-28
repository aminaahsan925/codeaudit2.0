"""AI review of findings: Gemini, then Groq, then rule-based.

Per finding, in order: Gemini if a Gemini key is configured, else Groq if
a Groq key is configured, else rule-based. A provider that errors, times
out (10s per call), or returns an unusable verdict falls through to the
next provider; when every provider fails, the finding gets rule-based
review. The model receives ONLY the masked snippet (max 500 chars),
file, line, rule id, and title, never full files.

The model must quote the exact code it refers to. The quote is verified
against the masked snippet (normalized whitespace); if it does not match,
the AI output is dropped and the finding gets rule-based review. Only
findings WITH a code snippet go to the model; live and journey findings
have no code to quote, so they get rule-based review directly.

Limits, so a provider outage cannot stall a run: at most
MAX_AI_REVIEWED_FINDINGS findings (highest severity first) go to a model,
the whole model stage has a time budget of AI_REVIEW_BUDGET_SECONDS (each
call's timeout is capped by what is left), and a provider that fails
MAX_CONSECUTIVE_PROVIDER_FAILURES times in a row is not called again for
the run. Every other finding keeps the engine verdict (rule-based review).
The model names are the GEMINI_MODEL / GROQ_MODEL constants below.

Obvious noise is never "confirmed" (see rules.noise_review): placeholder
or test secrets, lines with a suppression marker, and findings from test,
fixture or example files. They skip the model, and the same guard runs
again after every review path in case a model "confirms" one anyway.

A report is always produced: reviewing one finding never raises, and a
failure never stops the rest. API keys come from `Settings` only, never
from the environment, and are never logged. The Gemini key is sent in a
header, never in the URL.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from pydantic import SecretStr

from app.core.config import Settings
from app.schemas.finding import AIVerdict, AIVerdictLabel, Finding, Severity

from .rules import MAX_SNIPPET, noise_review, rule_based_review

# Model names: change here to move to a newer model.
GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GROQ_MODEL = "llama-3.3-70b-versatile"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
TIMEOUT = 10.0  # per provider call

# Review limits (see module docstring).
MAX_AI_REVIEWED_FINDINGS = 30
AI_REVIEW_BUDGET_SECONDS = 60.0
MAX_CONSECUTIVE_PROVIDER_FAILURES = 3
# Below this many seconds left, a model call is not worth starting.
MIN_CALL_SECONDS = 1.0

_SEVERITY_RANK = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
}

# Monotonic clock; tests replace it to simulate a slow provider.
_clock: Callable[[], float] = time.monotonic


def gemini_url(model: str | None = None) -> str:
    """The generateContent URL for a Gemini model (GEMINI_MODEL by default)."""
    return f"{GEMINI_BASE_URL}/{model or GEMINI_MODEL}:generateContent"


AI_FIX_HEADING = "## AI suggested fix"
RULE_FIX_HEADING = "## Suggested fix"

_VERDICTS = {
    "confirmed": AIVerdictLabel.CONFIRMED,
    "likely false positive": AIVerdictLabel.LIKELY_FALSE_POSITIVE,
    "likely_false_positive": AIVerdictLabel.LIKELY_FALSE_POSITIVE,
    "needs review": AIVerdictLabel.NEEDS_REVIEW,
    "needs_review": AIVerdictLabel.NEEDS_REVIEW,
}


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def quote_matches(quote: str, snippet: str) -> bool:
    """True when the AI's quote appears in the (masked) snippet."""
    normalized_quote = _normalize(quote)
    if len(normalized_quote) < 8:
        return False
    return normalized_quote in _normalize(snippet)


def _parse_ai_json(text: str) -> dict | None:
    """Pull a JSON object out of an AI reply (fences tolerated)."""
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _prompt(finding: Finding) -> str:
    snippet = (finding.snippet or "")[:MAX_SNIPPET]
    where = ""
    if finding.file:
        where = f"{finding.file}:{finding.start_line}" if finding.start_line else finding.file
    return (
        "You review a pre-launch security finding. Reply with JSON only, "
        'no other text, using these keys: verdict ("confirmed" or '
        '"likely false positive"), explanation (one or two plain-English '
        "sentences), fixed_snippet (a short corrected code snippet), "
        "quote (the exact code from the snippet below that the finding "
        'refers to, copied word for word). Answer "likely false positive" '
        "when the value is a placeholder or test value, or the file is a "
        "test, fixture or example. "
        f"Rule: {finding.rule_id}. Title: {finding.title}. "
        f"Where: {where}. Code snippet:\n{snippet}"
    )


def _gemini_review(
    finding: Finding, api_key: str, client: httpx.Client, timeout: float = TIMEOUT
) -> dict | None:
    try:
        response = client.post(
            gemini_url(),
            headers={"x-goog-api-key": api_key},
            json={"contents": [{"parts": [{"text": _prompt(finding)}]}]},
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception:
        # Any provider error (network, HTTP status, bad payload) means the
        # next provider (or rule-based review) takes over. Nothing is
        # logged here: provider errors never reach logs or reports.
        return None
    return _parse_ai_json(text)


def _groq_review(
    finding: Finding, api_key: str, client: httpx.Client, timeout: float = TIMEOUT
) -> dict | None:
    try:
        response = client.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": GROQ_MODEL,
                "messages": [{"role": "user", "content": _prompt(finding)}],
                "temperature": 0,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()
        text = data["choices"][0]["message"]["content"]
    except Exception:
        return None
    return _parse_ai_json(text)


def _key(value: SecretStr | None) -> str | None:
    if value is None:
        return None
    text = value.get_secret_value().strip()
    return text or None


def _usable_verdict(result: dict | None) -> AIVerdictLabel | None:
    """The verdict label a provider result carries, or None if unusable."""
    if not result:
        return None
    return _VERDICTS.get(str(result.get("verdict") or "").strip().lower())


ProviderFn = Callable[[Finding, str, httpx.Client, float], "dict | None"]


@dataclass
class _ReviewBudget:
    """Shared limits for one review_findings call."""

    deadline: float
    failures: dict[str, int] = field(default_factory=dict)

    def remaining(self) -> float:
        return self.deadline - _clock()

    def call_timeout(self) -> float | None:
        """Timeout for the next call, or None when the budget is spent."""
        left = self.remaining()
        if left < MIN_CALL_SECONDS:
            return None
        return min(TIMEOUT, left)

    def provider_down(self, name: str) -> bool:
        return self.failures.get(name, 0) >= MAX_CONSECUTIVE_PROVIDER_FAILURES

    def record(self, name: str, *, ok: bool) -> None:
        self.failures[name] = 0 if ok else self.failures.get(name, 0) + 1


def _provider_review(
    finding: Finding, settings: Settings, client: httpx.Client, budget: _ReviewBudget
) -> tuple[dict, AIVerdictLabel] | None:
    """Try each configured provider in order; None if none yields a verdict."""
    providers: list[tuple[str, str | None, ProviderFn]] = [
        ("gemini", _key(settings.gemini_api_key), _gemini_review),
        ("groq", _key(settings.groq_api_key), _groq_review),
    ]
    for name, api_key, call in providers:
        if not api_key or budget.provider_down(name):
            continue
        timeout = budget.call_timeout()
        if timeout is None:
            return None
        result = call(finding, api_key, client, timeout)
        verdict = _usable_verdict(result)
        budget.record(name, ok=result is not None)
        if result is not None and verdict is not None:
            return result, verdict
    return None


def _append_fix(finding: Finding, heading: str, snippet: str) -> None:
    block = f"{heading}\n\n```\n{snippet.strip()}\n```"
    existing = (finding.fix_guidance or "").rstrip()
    finding.fix_guidance = f"{existing}\n\n{block}" if existing else block


def _apply_rule_based(finding: Finding) -> None:
    verdict, fixed_snippet = rule_based_review(finding)
    finding.ai_verdict = verdict
    if fixed_snippet:
        _append_fix(finding, RULE_FIX_HEADING, fixed_snippet)


def _fallback_review(finding: Finding) -> None:
    """Last-resort review that cannot raise."""
    try:
        _apply_rule_based(finding)
    except Exception:
        finding.ai_verdict = AIVerdict(
            verdict=AIVerdictLabel.NEEDS_REVIEW,
            reason="This finding could not be reviewed automatically.",
            quoted_code="",
        )


def _enforce_noise_guard(finding: Finding) -> None:
    """Never leave obvious noise "confirmed", whatever path reviewed it."""
    try:
        guarded = noise_review(finding)
    except Exception:
        return
    if guarded is None:
        return
    current = finding.ai_verdict
    if current is None or current.verdict == AIVerdictLabel.CONFIRMED:
        finding.ai_verdict = guarded


def _review_one(
    finding: Finding,
    settings: Settings,
    client: httpx.Client,
    budget: _ReviewBudget | None,
) -> None:
    """Review one finding; `budget` None means no model call (engine verdict)."""
    snippet = finding.snippet
    if not snippet or budget is None or noise_review(finding) is not None:
        _apply_rule_based(finding)
        return
    reviewed = _provider_review(finding, settings, client, budget)
    if reviewed is None:
        _apply_rule_based(finding)
        return
    result, verdict = reviewed
    quote = (result.get("quote") or "").strip()
    if not quote_matches(quote, snippet):
        # The model did not quote the exact code: drop its output.
        _apply_rule_based(finding)
        return
    reason = (result.get("explanation") or "").strip()
    if not reason:
        reason = rule_based_review(finding)[0].reason
    finding.ai_verdict = AIVerdict(verdict=verdict, reason=reason, quoted_code=quote)
    fixed = (result.get("fixed_snippet") or "").strip()
    if fixed:
        _append_fix(finding, AI_FIX_HEADING, fixed)


def _model_candidates(findings: list[Finding]) -> set[int]:
    """Indices a model may review: MAX_AI_REVIEWED_FINDINGS, worst first."""
    eligible = [index for index, finding in enumerate(findings) if finding.snippet]
    eligible.sort(key=lambda index: _SEVERITY_RANK.get(findings[index].severity, 99))
    return set(eligible[:MAX_AI_REVIEWED_FINDINGS])


def review_findings(findings: list[Finding], settings: Settings) -> list[Finding]:
    """Set `ai_verdict` (and fix snippets) on every finding, in place.

    Returns the same list. A failure reviewing one finding never raises
    and never stops the rest; that finding gets rule-based review. Only
    the MAX_AI_REVIEWED_FINDINGS highest-severity findings with a snippet
    can reach a model, within AI_REVIEW_BUDGET_SECONDS overall.
    """
    candidates = _model_candidates(findings)
    budget = _ReviewBudget(deadline=_clock() + AI_REVIEW_BUDGET_SECONDS)
    with httpx.Client(timeout=TIMEOUT, trust_env=False) as client:
        for index, finding in enumerate(findings):
            try:
                _review_one(finding, settings, client, budget if index in candidates else None)
            except Exception:
                _fallback_review(finding)
            _enforce_noise_guard(finding)
    return findings
