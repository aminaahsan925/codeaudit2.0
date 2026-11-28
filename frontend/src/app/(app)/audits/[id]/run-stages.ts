import type { AuditRun } from "@/lib/api";
import type { components } from "@/types/api";

/*
  The run page pipeline, derived only from fields the run already returns.

  The API has no per-stage field, but the runner writes fixed progress
  values as it finishes each stage (backend/app/services/runs/runner.py):
  5 running, 15 code fetched, 40 code scan done, 60 live checks done,
  80 journey done, 85 dedupe done, 90 AI review done, 100 finished.
  On failure progress stays where it was, so it also names the stage that
  failed.

  What was checked is only stored when the run finishes (code_checked,
  live_checked, journey_ran and the two skip reasons). Before that the page
  knows only what the run row shows: no live URL skips the live stages, and
  a run past the live stage whose domain is still unverified skipped both
  (the runner marks the domain verified before it probes anything). Any
  other live stage the run has passed is "ran": it happened, but whether it
  reached the site is only known at the end. It is never shown as done
  until the server says so.
*/

export type LiveSkippedReason = components["schemas"]["LiveSkippedReason"];
export type JourneySkippedReason = components["schemas"]["JourneySkippedReason"];

export type StageId = "fetch" | "scan" | "live" | "journey" | "review" | "report";

export type StageState =
  | "pending"
  | "running"
  | "done"
  | "ran"
  | "failed"
  | "skipped"
  | "not_run";

export interface StageDef {
  id: StageId;
  label: string;
  /** What the stage does, in plain words. */
  detail: string;
  /** What to do when this stage is the one that failed. */
  failureHint: string;
  /** Progress at which the stage starts and the value written when it ends. */
  start: number;
  end: number;
  needsLiveUrl?: boolean;
}

export const STAGES: readonly StageDef[] = [
  {
    id: "fetch",
    label: "Get the code",
    detail: "Clone the GitHub repo or unpack the zip.",
    failureHint:
      "Check that the GitHub repo is public and the URL is right, or upload the code as a zip.",
    start: 0,
    end: 15,
  },
  {
    id: "scan",
    label: "Scan the code",
    detail: "Look for leaked keys, injection, weak access rules and risky packages.",
    failureHint: "Try again. If it fails again, upload a smaller zip without build output.",
    start: 15,
    end: 40,
  },
  {
    id: "live",
    label: "Check the live site",
    detail: "Probe headers, cookies and exposed files on the live URL.",
    failureHint: "Check that the live site is up and reachable from the internet.",
    start: 40,
    end: 60,
    needsLiveUrl: true,
  },
  {
    id: "journey",
    label: "Walk the login journey",
    detail: "Sign up, log in and try the main flows with the test login.",
    failureHint: "Check that the test login works on the live site.",
    start: 60,
    end: 80,
    needsLiveUrl: true,
  },
  {
    id: "review",
    label: "Review the findings",
    detail: "Merge duplicates and double-check each finding.",
    failureHint: "Try again in a minute.",
    start: 80,
    end: 90,
  },
  {
    id: "report",
    label: "Write the report",
    detail: "Score the risk and pick the verdict.",
    failureHint: "Try again in a minute.",
    start: 90,
    end: 100,
  },
];

export const STAGE_STATE_LABEL: Record<StageState, string> = {
  pending: "Waiting",
  running: "Running",
  done: "Done",
  ran: "Ran",
  failed: "Failed",
  skipped: "Skipped",
  not_run: "Not run",
};

/* Why a stage was skipped, in plain words, and what to do about it. */

const LIVE_SKIP_TEXT: Record<LiveSkippedReason, string> = {
  no_live_url: "Live site not checked: no live URL was given.",
  domain_not_verified: "Live site not checked: domain not verified.",
  live_checks_failed:
    "Live site not checked: the site could not be reached or the checks did not finish.",
};

const LIVE_SKIP_HINT: Record<LiveSkippedReason, string | null> = {
  no_live_url: "Add the live URL to a new audit to check headers, cookies and exposed files.",
  domain_not_verified: "Verify that you own the domain, then run the audit again.",
  live_checks_failed: "Check that the site is up and reachable from the internet, then run again.",
};

const JOURNEY_SKIP_TEXT: Record<JourneySkippedReason, string> = {
  no_live_url: "Login journey not run: no live URL was given.",
  domain_not_verified: "Login journey not run: domain not verified.",
  no_test_login: "Login journey not run: no test login was given.",
  journey_failed:
    "Login journey not finished: the browser could not complete it on the live site.",
  no_shop_signup: "Login journey not run: the site has no sign-up page to walk through.",
};

const JOURNEY_SKIP_HINT: Record<JourneySkippedReason, string | null> = {
  no_live_url: null,
  domain_not_verified: "Verify that you own the domain, then run the audit again.",
  no_test_login: "Add a test login to a new audit to check the pages behind it.",
  journey_failed: "Check that the test login works on the live site, then run again.",
  no_shop_signup: null,
};

export function liveSkipText(reason: LiveSkippedReason | null): string {
  return reason ? LIVE_SKIP_TEXT[reason] : "Live site not checked.";
}

export function journeySkipText(reason: JourneySkippedReason | null): string {
  return reason ? JOURNEY_SKIP_TEXT[reason] : "Login journey not run.";
}

export interface StageView extends StageDef {
  state: StageState;
  /** Replaces `detail` on the stage row: why it was skipped, or what is not known yet. */
  note?: string;
  /** What to do about a skipped stage, when there is something to do. */
  hint?: string | null;
}

type RunFields = Pick<AuditRun, "status" | "progress" | "live_url"> &
  Partial<
    Pick<
      AuditRun,
      | "domain_verified"
      | "code_checked"
      | "live_checked"
      | "live_skipped_reason"
      | "journey_ran"
      | "journey_skipped_reason"
    >
  >;

interface Skip {
  note: string;
  hint: string | null;
}

const RAN_NOTE_ACTIVE = "Whether it reached the site shows when the audit finishes.";
const RAN_NOTE_STOPPED = "The audit stopped before it could say whether this reached the site.";

function liveSkip(stage: StageDef, reason: "no_live_url" | "domain_not_verified"): Skip {
  return stage.id === "live"
    ? { note: LIVE_SKIP_TEXT[reason], hint: LIVE_SKIP_HINT[reason] }
    : { note: JOURNEY_SKIP_TEXT[reason], hint: JOURNEY_SKIP_HINT[reason] };
}

/** Why this stage was skipped, or null when it ran (or may still run). */
function skipFor(stage: StageDef, run: RunFields, progress: number): Skip | null {
  if (stage.id === "scan" && run.status === "succeeded" && run.code_checked === false) {
    return { note: "Code not checked.", hint: null };
  }
  if (!stage.needsLiveUrl) return null;
  if (!run.live_url) return liveSkip(stage, "no_live_url");

  if (run.status === "succeeded") {
    if (stage.id === "live") {
      if (run.live_checked !== false) return null;
      const reason = run.live_skipped_reason ?? null;
      return { note: liveSkipText(reason), hint: reason ? LIVE_SKIP_HINT[reason] : null };
    }
    if (run.journey_ran !== false) return null;
    const reason = run.journey_skipped_reason ?? null;
    return { note: journeySkipText(reason), hint: reason ? JOURNEY_SKIP_HINT[reason] : null };
  }

  // Still going, failed or cancelled: past the domain check with the
  // domain still unverified, so neither live stage probes the site.
  if (progress >= 60 && run.domain_verified === false) return liveSkip(stage, "domain_not_verified");
  return null;
}

/**
 * The stage that holds a progress value: the last one whose start it has
 * reached. A skipped stage passes to the next one that runs (the last stage
 * never skips).
 */
function stageIndexAt(progress: number, skippable: (stage: StageDef) => boolean): number {
  let index = 0;
  STAGES.forEach((stage, i) => {
    if (progress >= stage.start) index = i;
  });
  while (index < STAGES.length - 1 && skippable(STAGES[index] as StageDef)) index += 1;
  return index;
}

/** Each stage with its state for this run. */
export function getStages(run: RunFields): StageView[] {
  const progress = Math.min(100, Math.max(0, run.progress));
  const skips = new Map(STAGES.map((stage) => [stage.id, skipFor(stage, run, progress)]));
  const skipped = (stage: StageDef) => skips.get(stage.id) != null;

  const view = (stage: StageDef, state: StageState): StageView => {
    const skip = skips.get(stage.id);
    if (skip) return { ...stage, state: "skipped", note: skip.note, hint: skip.hint };
    return { ...stage, state };
  };
  /** A passed stage. A live stage only "ran": the server says at the end whether it reached the site. */
  const passed = (stage: StageDef, stopped: boolean): StageView =>
    stage.needsLiveUrl
      ? { ...stage, state: "ran", note: stopped ? RAN_NOTE_STOPPED : RAN_NOTE_ACTIVE }
      : { ...stage, state: "done" };

  if (run.status === "succeeded") return STAGES.map((stage) => view(stage, "done"));
  if (run.status === "queued") return STAGES.map((stage) => view(stage, "pending"));

  if (run.status === "running") {
    const current = stageIndexAt(progress, skipped);
    return STAGES.map((stage, i) => {
      if (skipped(stage)) return view(stage, "skipped");
      if (i < current) return passed(stage, false);
      return view(stage, i === current ? "running" : "pending");
    });
  }

  // Failed or cancelled. A run that never reached 5 percent never started a
  // stage, so none is blamed.
  const started = progress >= 5;
  const current = started ? stageIndexAt(progress, skipped) : -1;
  const stopped: StageState = run.status === "failed" ? "failed" : "not_run";
  return STAGES.map((stage, i) => {
    if (skipped(stage)) return view(stage, "skipped");
    if (i < current) return passed(stage, true);
    return view(stage, i === current ? stopped : "not_run");
  });
}

/** The stage that is running, or that failed, if there is one. */
export function findStage(stages: StageView[], state: "running" | "failed"): StageView | undefined {
  return stages.find((stage) => stage.state === state);
}

/** The stages this run skipped, each with its plain reason. */
export function skippedStages(stages: StageView[]): StageView[] {
  return stages.filter((stage) => stage.state === "skipped");
}

/** "45 s", "3 min 12 s", "14 min" for a duration in milliseconds. */
export function formatDuration(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  if (total < 60) return `${total} s`;
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  if (minutes >= 10 || seconds === 0) return `${minutes} min`;
  return `${minutes} min ${seconds} s`;
}

/** Milliseconds between two ISO timestamps, or null when either is missing or unparseable. */
export function msBetween(from: string | null, to: string | number | null): number | null {
  if (!from || to === null) return null;
  const start = new Date(from).getTime();
  const end = typeof to === "number" ? to : new Date(to).getTime();
  if (Number.isNaN(start) || Number.isNaN(end)) return null;
  return Math.max(0, end - start);
}

/** After this long running, the page says the audit is taking longer than usual. */
export const SLOW_RUN_MS = 3 * 60 * 1000;

/**
 * A running audit with no heartbeat for this long seems stuck. Matches the
 * server's stale limit (run_stale_after_seconds, 180 s): the server fails
 * such a run on its next read, and the page keeps polling until it does.
 */
export const STUCK_AFTER_MS = 3 * 60 * 1000;

/** Polls failing for this long, with a run already on screen, also count as stuck. */
export const POLL_FAILING_AFTER_MS = 20_000;

export type StuckReason = "no_heartbeat" | "unreachable";

export interface StuckInput {
  run: Pick<AuditRun, "status" | "heartbeat_at" | "started_at">;
  now: number;
  /** When the last poll succeeded and when the last one failed, in ms (0 for never). */
  dataUpdatedAt: number;
  errorUpdatedAt: number;
}

/**
 * Why a run that is still going seems stuck, or null when it looks fine.
 * The last sign of life is the heartbeat, or the start time before the
 * first heartbeat (the same rule the server uses).
 */
export function stuckReason({ run, now, dataUpdatedAt, errorUpdatedAt }: StuckInput): StuckReason | null {
  if (run.status !== "running" && run.status !== "queued") return null;
  if (errorUpdatedAt > dataUpdatedAt && errorUpdatedAt - dataUpdatedAt >= POLL_FAILING_AFTER_MS) {
    return "unreachable";
  }
  if (run.status !== "running") return null;
  const quiet = msBetween(run.heartbeat_at ?? run.started_at, now);
  return quiet !== null && quiet >= STUCK_AFTER_MS ? "no_heartbeat" : null;
}
