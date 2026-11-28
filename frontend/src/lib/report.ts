/*
  Display vocabulary for Launch Report values.

  The value unions are derived from the generated OpenAPI types
  (src/types/api.ts); the labels are the display copy for them.
*/

import type { components } from "@/types/api";

export type Severity = components["schemas"]["Severity"];
export type Verdict = components["schemas"]["Verdict"];
export type AuditRunStatus = components["schemas"]["AuditRunStatus"];
export type FindingCategory = components["schemas"]["FindingCategory"];
export type FindingEngine = components["schemas"]["FindingEngine"];
export type Confidence = components["schemas"]["Confidence"];
export type AIVerdictLabel = components["schemas"]["AIVerdictLabel"];
export type LiveSkippedReason = components["schemas"]["LiveSkippedReason"];
export type JourneySkippedReason = components["schemas"]["JourneySkippedReason"];
export type JourneyStepStatus = "passed" | "failed" | "skipped";

export const SEVERITIES = ["critical", "high", "medium", "low"] as const satisfies readonly Severity[];

export const VERDICTS = ["launch", "fix_first", "do_not_launch"] as const satisfies readonly Verdict[];

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
};

export const VERDICT_LABEL: Record<Verdict, string> = {
  launch: "Launch",
  fix_first: "Fix first",
  do_not_launch: "Do not launch",
};

export const VERDICT_SUMMARY: Record<Verdict, string> = {
  launch: "No blocking problems found.",
  fix_first: "Fix the listed problems before you launch.",
  do_not_launch: "Serious problems put users or data at risk.",
};

export const RUN_STATUS_LABEL: Record<AuditRunStatus, string> = {
  queued: "Queued",
  running: "Running",
  succeeded: "Finished",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** Statuses that still change: the run page polls while one of these holds. */
export function isActiveRunStatus(status: AuditRunStatus): boolean {
  return status === "queued" || status === "running";
}

export function isTerminalRunStatus(status: AuditRunStatus): boolean {
  return !isActiveRunStatus(status);
}

export const CATEGORY_LABEL: Record<FindingCategory, string> = {
  secrets: "Secrets",
  injection: "Injection",
  auth: "Auth",
  access_control: "Access control",
  config: "Config",
  dependency: "Dependency",
  ssrf: "SSRF",
  xss: "XSS",
  data_exposure: "Data exposure",
  other: "Other",
};

export const ENGINE_LABEL: Record<FindingEngine, string> = {
  native: "Built-in check",
  semgrep: "Semgrep",
  gitleaks: "Gitleaks",
  osv: "OSV",
  vibe: "Vibe check",
  live: "Live check",
  journey: "Journey",
  ai: "AI review",
};

export const CONFIDENCE_LABEL: Record<Confidence, string> = {
  high: "High confidence",
  medium: "Medium confidence",
  low: "Low confidence",
};

export const AI_VERDICT_LABEL: Record<AIVerdictLabel, string> = {
  confirmed: "Confirmed",
  likely_false_positive: "Likely false positive",
  needs_review: "Needs review",
};

export const JOURNEY_STEP_STATUS_LABEL: Record<JourneyStepStatus, string> = {
  passed: "Passed",
  failed: "Failed",
  skipped: "Skipped",
};

/** Formats a 0-10 risk score with one decimal, clamped to the valid range. */
export function formatRiskScore(score: number): string {
  const clamped = Math.min(10, Math.max(0, score));
  return clamped.toFixed(1);
}

/**
 * Plain-language reading of a rerun score change (current minus previous,
 * so negative is an improvement). Null when there is no previous run.
 * When both scores are given, the pair is shown too ("8.3 to 5.3"), so a
 * reader can see where the score came from, not just how far it moved.
 */
export function scoreChangeLabel(
  scoreChange: number | null,
  previousScore?: number | null,
  currentScore?: number | null,
): string | null {
  if (scoreChange === null) return null;
  if (scoreChange === 0) return "Risk score unchanged since the last run.";
  const magnitude = formatRiskScore(Math.abs(scoreChange));
  const base =
    scoreChange < 0
      ? `Risk score down ${magnitude} since the last run.`
      : `Risk score up ${magnitude} since the last run.`;
  if (previousScore == null || currentScore == null) return base;
  const pair = `${formatRiskScore(previousScore)} to ${formatRiskScore(currentScore)}`;
  return `${base.slice(0, -1)} (${pair}).`;
}

/** What a run covered, from the run's coverage fields. */
export interface Coverage {
  codeChecked: boolean;
  liveChecked: boolean;
  journeyRan: boolean;
  /** Why the live checks did not run; null when they ran or the reason is unknown. */
  liveSkippedReason: LiveSkippedReason | null;
  journeySkippedReason: JourneySkippedReason | null;
}

export function runCoverage(run: {
  code_checked: boolean;
  live_checked: boolean;
  journey_ran: boolean;
  live_url: string | null;
  live_skipped_reason: LiveSkippedReason | null;
  journey_skipped_reason: JourneySkippedReason | null;
}): Coverage {
  const liveSkippedReason = run.live_checked
    ? null
    : (run.live_skipped_reason ?? (run.live_url === null ? "no_live_url" : null));
  return {
    codeChecked: run.code_checked,
    liveChecked: run.live_checked,
    journeyRan: run.journey_ran,
    liveSkippedReason,
    journeySkippedReason: run.journey_ran ? null : run.journey_skipped_reason,
  };
}

/** The three parts of the coverage line, worded by outcome. */
export function coverageItems(coverage: Coverage): { key: "code" | "live" | "journey"; done: boolean; label: string }[] {
  return [
    {
      key: "code",
      done: coverage.codeChecked,
      label: coverage.codeChecked ? "Code checked" : "Code not checked",
    },
    {
      key: "live",
      done: coverage.liveChecked,
      label: coverage.liveChecked ? "Live site checked" : "Live site not checked",
    },
    {
      key: "journey",
      done: coverage.journeyRan,
      label: coverage.journeyRan ? "Login journey run" : "Login journey not run",
    },
  ];
}

/** Banner title when the live site was not checked. */
export const LIVE_SKIPPED_TITLE: Record<LiveSkippedReason, string> = {
  domain_not_verified: "Live site not checked: domain not verified",
  live_checks_failed: "Live site not checked: the checks could not finish",
  no_live_url: "Live site not checked: no live URL was given",
};

/** What the skipped live check means for the report, for anyone reading it. */
export const LIVE_SKIPPED_BODY: Record<LiveSkippedReason, string> = {
  domain_not_verified:
    "A live URL was given, but its domain was not verified, so the audit sent no requests to the site. The verdict and score cover the code only.",
  live_checks_failed:
    "The audit tried to check the live site but could not reach it or finish in time. The verdict and score cover the code only.",
  no_live_url:
    "This audit checked the code only. Headers, exposed pages and the login journey on the live site were not tested.",
};

/** What the owner can do about it. Not shown on the shared report. */
export const LIVE_SKIPPED_NEXT_STEP: Record<LiveSkippedReason, string> = {
  domain_not_verified: "Verify the domain, then rerun the audit to check the live site.",
  live_checks_failed: "Make sure the site is up and reachable, then rerun the audit.",
  no_live_url: "Start a new audit with the live site URL to check it too.",
};

/** Shown in the verdict hero when the live site was not checked and the server gave no reason. */
export const CODE_ONLY_VERDICT_NOTE =
  "Based on the code only. The live site was not checked.";

/**
 * "2 findings in tests, fixtures or examples are shown but do not count
 * toward the score." Null when nothing was excluded.
 */
export function excludedFromScoreNote(count: number): string | null {
  if (count <= 0) return null;
  return count === 1
    ? "1 finding in tests, fixtures or examples is shown but does not count toward the score."
    : `${count} findings in tests, fixtures or examples are shown but do not count toward the score.`;
}
