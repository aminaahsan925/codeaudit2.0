"""Scanner noise control: excludes, inline suppressions, test-like paths.

Applied by the scan runner after every engine has run:

1. Findings in files matching the exclude patterns are dropped (the walker
   already skips them for native/vibe; this also covers external tools,
   which scan the whole tree themselves).
2. Inline markers on the flagged line:
   - `gitleaks:allow` or `launchaudit:ignore`: the finding is dropped.
   - `noqa: S105` / `S106` / `S107` (ruff/bandit "hardcoded password"):
     a secret finding is kept but marked low confidence, because the
     author has flagged the value as a deliberate test value.
3. A finding that still comes from a test-like path (is_test_like_path) is
   low confidence and carries TEST_PATH_NOTE in evidence.notes.

Gitleaks findings come from git history, whose lines may differ from the
current tree; gitleaks applies its own `gitleaks:allow` handling there, so
the line check is skipped for them.
"""

import re
from collections.abc import Callable, Iterable

from app.schemas.finding import Confidence, Finding, FindingCategory, FindingEngine

from .paths import TEST_PATH_NOTE, is_test_like_path, matches_any

SKIP_MARKER_RE = re.compile(r"gitleaks:allow|launchaudit:ignore", re.IGNORECASE)
NOQA_SECRET_RE = re.compile(r"noqa\s*:[^\n]*?\bS10[5-7]\b", re.IGNORECASE)

NOQA_NOTE = "Marked as a deliberate test value by an inline noqa comment"

LineLookup = Callable[[str, int], str | None]


def has_skip_marker(text: str | None) -> bool:
    """True when the text carries `gitleaks:allow` or `launchaudit:ignore`."""
    return bool(text) and bool(SKIP_MARKER_RE.search(text or ""))


def has_noqa_secret_marker(text: str | None) -> bool:
    """True when the text carries a `noqa: S105/S106/S107` comment."""
    return bool(text) and bool(NOQA_SECRET_RE.search(text or ""))


def has_suppression_marker(text: str | None) -> bool:
    """True when the text carries any inline suppression marker."""
    return has_skip_marker(text) or has_noqa_secret_marker(text)


def add_note(finding: Finding, note: str) -> None:
    """Append a sentence to evidence.notes once."""
    existing = (finding.evidence.notes or "").strip()
    if note in existing:
        return
    if existing and not existing.endswith((".", "!", "?")):
        existing += "."
    finding.evidence.notes = f"{existing} {note}." if existing else f"{note}."


def mark_low_confidence(finding: Finding, note: str) -> None:
    finding.confidence = Confidence.LOW
    add_note(finding, note)


def apply_noise_rules(
    findings: Iterable[Finding],
    line_at: LineLookup,
    exclude_patterns: Iterable[str] = (),
) -> list[Finding]:
    """Drop excluded and suppressed findings; downgrade test-like ones.

    `line_at(rel_path, line)` returns the raw source line (or None).
    """
    patterns = tuple(exclude_patterns)
    kept: list[Finding] = []
    for finding in findings:
        if finding.file and patterns and matches_any(finding.file, patterns):
            continue
        line = None
        if finding.file and finding.start_line and finding.engine != FindingEngine.GITLEAKS:
            line = line_at(finding.file, finding.start_line)
        if has_skip_marker(line):
            continue
        if finding.category == FindingCategory.SECRETS and has_noqa_secret_marker(line):
            mark_low_confidence(finding, NOQA_NOTE)
        if is_test_like_path(finding.file):
            mark_low_confidence(finding, TEST_PATH_NOTE)
        kept.append(finding)
    return kept
