import { describe, expect, it } from "vitest";

import { coverageItems, excludedFromScoreNote, runCoverage } from "@/lib/report";

import { makeRun } from "./fixtures";

describe("runCoverage", () => {
  it("reads the run's coverage flags", () => {
    expect(runCoverage(makeRun({ journey_ran: true }))).toEqual({
      codeChecked: true,
      liveChecked: true,
      journeyRan: true,
      liveSkippedReason: null,
      journeySkippedReason: null,
    });
  });

  it("keeps the live skip reason only when the live checks did not run", () => {
    expect(
      runCoverage(makeRun({ live_checked: false, live_skipped_reason: "domain_not_verified" }))
        .liveSkippedReason,
    ).toBe("domain_not_verified");
    expect(
      runCoverage(makeRun({ live_checked: true, live_skipped_reason: "domain_not_verified" }))
        .liveSkippedReason,
    ).toBeNull();
  });

  it("treats a run without a live URL as code only", () => {
    expect(
      runCoverage(makeRun({ live_url: null, live_checked: false, live_skipped_reason: null }))
        .liveSkippedReason,
    ).toBe("no_live_url");
  });

  it("does not invent a reason when a live URL was given and none was recorded", () => {
    expect(
      runCoverage(makeRun({ live_checked: false, live_skipped_reason: null })).liveSkippedReason,
    ).toBeNull();
  });
});

describe("coverageItems", () => {
  it("words each part by its outcome", () => {
    const labels = (run: Parameters<typeof runCoverage>[0]) =>
      coverageItems(runCoverage(run)).map((item) => item.label);
    expect(labels(makeRun({ journey_ran: true }))).toEqual([
      "Code checked",
      "Live site checked",
      "Login journey run",
    ]);
    expect(
      labels(makeRun({ code_checked: false, live_checked: false, journey_ran: false })),
    ).toEqual(["Code not checked", "Live site not checked", "Login journey not run"]);
  });
});

describe("excludedFromScoreNote", () => {
  it("is null when nothing was excluded", () => {
    expect(excludedFromScoreNote(0)).toBeNull();
  });

  it("uses the singular and plural", () => {
    expect(excludedFromScoreNote(1)).toBe(
      "1 finding in tests, fixtures or examples is shown but does not count toward the score.",
    );
    expect(excludedFromScoreNote(4)).toBe(
      "4 findings in tests, fixtures or examples are shown but do not count toward the score.",
    );
  });
});
