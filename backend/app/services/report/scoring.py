"""Risk scoring: pure functions over Pydantic findings.

Weights and verdict bands come from the build contract (CONTRACT.md v2):
Critical 3.0, High 2.0, Medium 1.0, Low 0.3; risk is the sum capped at 10,
rounded to 1 decimal. Verdict: risk <= 2.0 launch, 2.1 to 5.0 fix first,
above 5.0 do not launch.

Findings from test-like paths (tests, fixtures, examples, vendored or built
code; see `app.services.scan.paths.is_test_like_path`) are still reported
but never count towards the score or the verdict.

Coverage honesty: when a live URL was given but the live site was not
checked, the verdict is never "launch" (at least "fix first"), because a
clean code scan says nothing about the deployed app.
"""

from collections.abc import Sequence

from app.schemas.audit_run import Verdict
from app.schemas.finding import Finding, Severity
from app.services.scan.paths import is_test_like_path

SEVERITY_WEIGHTS: dict[Severity, float] = {
    Severity.CRITICAL: 3.0,
    Severity.HIGH: 2.0,
    Severity.MEDIUM: 1.0,
    Severity.LOW: 0.3,
}

MAX_RISK = 10.0
LAUNCH_MAX_RISK = 2.0
FIX_FIRST_MAX_RISK = 5.0


def severity_weight(severity: Severity) -> float:
    """Risk weight of one finding at this severity."""
    return SEVERITY_WEIGHTS[severity]


def counts_towards_score(finding: Finding) -> bool:
    """False for findings in test-like paths: shown, but never scored."""
    return not is_test_like_path(finding.file)


def scoring_findings(findings: Sequence[Finding]) -> list[Finding]:
    """The findings that drive the score and verdict."""
    return [finding for finding in findings if counts_towards_score(finding)]


def compute_risk(findings: Sequence[Finding]) -> float:
    """Total risk of a finding set: capped sum of severity weights, 1 decimal.

    Findings from test-like paths are ignored.
    """
    total = sum(severity_weight(finding.severity) for finding in scoring_findings(findings))
    return round(min(MAX_RISK, total), 1)


def verdict_for(risk: float) -> Verdict:
    """Launch verdict for a risk score."""
    if risk <= LAUNCH_MAX_RISK:
        return Verdict.LAUNCH
    if risk <= FIX_FIRST_MAX_RISK:
        return Verdict.FIX_FIRST
    return Verdict.DO_NOT_LAUNCH


def verdict_for_run(risk: float, *, live_requested: bool, live_checked: bool) -> Verdict:
    """Verdict for a finished run, honest about what was checked.

    A live URL that was given but not checked caps the verdict at
    "fix first": the run cannot say the deployed app is safe to launch.
    """
    verdict = verdict_for(risk)
    if live_requested and not live_checked and verdict == Verdict.LAUNCH:
        return Verdict.FIX_FIRST
    return verdict


def live_check_capped_verdict(
    risk: float | None, verdict: Verdict | None, *, live_requested: bool, live_checked: bool
) -> bool:
    """True when the verdict was raised only because the live site was not checked."""
    if risk is None or verdict is None:
        return False
    return (
        live_requested
        and not live_checked
        and verdict_for(risk) == Verdict.LAUNCH
        and verdict == Verdict.FIX_FIRST
    )
