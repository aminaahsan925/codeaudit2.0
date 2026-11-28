import { describe, expect, it } from "vitest";

import {
  POLL_FAILING_AFTER_MS,
  STUCK_AFTER_MS,
  getStages,
  journeySkipText,
  liveSkipText,
  skippedStages,
  stuckReason,
} from "@/app/(app)/audits/[id]/run-stages";

const LIVE = "https://pocket-notes.example.app";

function stage(stages: ReturnType<typeof getStages>, id: string) {
  const found = stages.find((s) => s.id === id);
  if (!found) throw new Error(`No stage ${id}`);
  return found;
}

describe("skip text", () => {
  it("names every live skip reason in plain words", () => {
    expect(liveSkipText("domain_not_verified")).toBe("Live site not checked: domain not verified.");
    expect(liveSkipText("no_live_url")).toBe("Live site not checked: no live URL was given.");
    expect(liveSkipText("live_checks_failed")).toBe(
      "Live site not checked: the site could not be reached or the checks did not finish.",
    );
    expect(liveSkipText(null)).toBe("Live site not checked.");
  });

  it("names every journey skip reason in plain words", () => {
    expect(journeySkipText("no_live_url")).toBe("Login journey not run: no live URL was given.");
    expect(journeySkipText("domain_not_verified")).toBe(
      "Login journey not run: domain not verified.",
    );
    expect(journeySkipText("no_test_login")).toBe(
      "Login journey not run: no test login was given.",
    );
    expect(journeySkipText("journey_failed")).toBe(
      "Login journey not finished: the browser could not complete it on the live site.",
    );
    expect(journeySkipText("no_shop_signup")).toBe(
      "Login journey not run: the site has no sign-up page to walk through.",
    );
    expect(journeySkipText(null)).toBe("Login journey not run.");
  });
});

describe("getStages", () => {
  it("maps the runner's progress values to stages", () => {
    const states = (progress: number) =>
      getStages({ status: "running", progress, live_url: LIVE }).map((s) => s.state);
    expect(states(5)).toEqual(["running", "pending", "pending", "pending", "pending", "pending"]);
    expect(states(40)).toEqual(["done", "done", "running", "pending", "pending", "pending"]);
    // Past the live stages the outcome is not known yet: "ran", never "done".
    expect(states(90)).toEqual(["done", "done", "ran", "ran", "done", "running"]);
  });

  it("skips the live stages without a live URL, saying why", () => {
    const stages = getStages({ status: "running", progress: 60, live_url: null });
    expect(stages.map((s) => s.state)).toEqual([
      "done",
      "done",
      "skipped",
      "skipped",
      "running",
      "pending",
    ]);
    expect(stage(stages, "live").note).toBe("Live site not checked: no live URL was given.");
    expect(stage(stages, "journey").note).toBe("Login journey not run: no live URL was given.");
  });

  it("shows domain_not_verified while running once the domain check has passed", () => {
    const before = getStages({
      status: "running",
      progress: 40,
      live_url: LIVE,
      domain_verified: false,
    });
    expect(stage(before, "live").state).toBe("running");

    const after = getStages({
      status: "running",
      progress: 60,
      live_url: LIVE,
      domain_verified: false,
    });
    expect(stage(after, "live").state).toBe("skipped");
    expect(stage(after, "live").note).toBe("Live site not checked: domain not verified.");
    expect(stage(after, "journey").state).toBe("skipped");
    expect(stage(after, "journey").note).toBe("Login journey not run: domain not verified.");
    expect(stage(after, "review").state).toBe("running");
  });

  it("uses the finished run's coverage and never shows a skipped live check as done", () => {
    const stages = getStages({
      status: "succeeded",
      progress: 100,
      live_url: LIVE,
      code_checked: true,
      live_checked: false,
      live_skipped_reason: "live_checks_failed",
      journey_ran: false,
      journey_skipped_reason: "no_test_login",
    });
    expect(stage(stages, "live").state).toBe("skipped");
    expect(stage(stages, "live").note).toBe(
      "Live site not checked: the site could not be reached or the checks did not finish.",
    );
    expect(stage(stages, "journey").note).toBe("Login journey not run: no test login was given.");
    expect(skippedStages(stages).map((s) => s.id)).toEqual(["live", "journey"]);

    const checked = getStages({
      status: "succeeded",
      progress: 100,
      live_url: LIVE,
      live_checked: true,
      journey_ran: true,
    });
    expect(checked.map((s) => s.state)).toEqual(["done", "done", "done", "done", "done", "done"]);
  });

  it("blames the stage that held the progress when a run fails", () => {
    const stages = getStages({ status: "failed", progress: 15, live_url: LIVE });
    expect(stages.map((s) => s.state)).toEqual([
      "done",
      "failed",
      "not_run",
      "not_run",
      "not_run",
      "not_run",
    ]);
    expect(
      getStages({ status: "failed", progress: 0, live_url: null }).some((s) => s.state === "failed"),
    ).toBe(false);
  });
});

describe("stuckReason", () => {
  const now = Date.parse("2026-11-29T12:00:00Z");
  const ago = (ms: number) => new Date(now - ms).toISOString();
  const healthyPolls = { dataUpdatedAt: now, errorUpdatedAt: 0 };

  it("is stuck when a running audit has sent no heartbeat for 3 minutes", () => {
    const run = { status: "running" as const, started_at: ago(10 * 60_000), heartbeat_at: ago(STUCK_AFTER_MS + 1_000) };
    expect(stuckReason({ run, now, ...healthyPolls })).toBe("no_heartbeat");
  });

  it("is fine with a recent heartbeat, even on a long run", () => {
    const run = { status: "running" as const, started_at: ago(10 * 60_000), heartbeat_at: ago(15_000) };
    expect(stuckReason({ run, now, ...healthyPolls })).toBeNull();
  });

  it("falls back to the start time before the first heartbeat", () => {
    const run = { status: "running" as const, started_at: ago(STUCK_AFTER_MS + 1_000), heartbeat_at: null };
    expect(stuckReason({ run, now, ...healthyPolls })).toBe("no_heartbeat");
  });

  it("is stuck when polls keep failing", () => {
    const run = { status: "running" as const, started_at: ago(30_000), heartbeat_at: ago(5_000) };
    expect(
      stuckReason({ run, now, dataUpdatedAt: now - POLL_FAILING_AFTER_MS, errorUpdatedAt: now }),
    ).toBe("unreachable");
    expect(stuckReason({ run, now, dataUpdatedAt: now - 4_000, errorUpdatedAt: now })).toBeNull();
  });

  it("never applies to a finished run", () => {
    const run = { status: "failed" as const, started_at: ago(60 * 60_000), heartbeat_at: null };
    expect(stuckReason({ run, now, dataUpdatedAt: 0, errorUpdatedAt: now })).toBeNull();
  });
});
