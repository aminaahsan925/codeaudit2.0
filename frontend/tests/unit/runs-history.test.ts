import { beforeEach, describe, expect, it } from "vitest";

import {
  loadStoredRuns,
  mergeRunHistory,
  recordRun,
  removeStoredRun,
  RUNS_STORAGE_KEY,
} from "@/lib/runs-history";

import { makeRun } from "./fixtures";

beforeEach(() => {
  window.localStorage.clear();
});

describe("loadStoredRuns", () => {
  it("reads empty storage as an empty list", () => {
    expect(loadStoredRuns()).toEqual([]);
  });

  it("reads corrupt storage as an empty list", () => {
    window.localStorage.setItem(RUNS_STORAGE_KEY, "{not json");
    expect(loadStoredRuns()).toEqual([]);
  });

  it("reads malformed entries as an empty list", () => {
    window.localStorage.setItem(
      RUNS_STORAGE_KEY,
      JSON.stringify([{ id: 42, projectName: "x" }]),
    );
    expect(loadStoredRuns()).toEqual([]);
  });

  it("orders stored runs newest first", () => {
    window.localStorage.setItem(
      RUNS_STORAGE_KEY,
      JSON.stringify([
        { id: "old", projectName: "Old", createdAt: "2026-11-20T00:00:00Z" },
        { id: "new", projectName: "New", createdAt: "2026-11-24T00:00:00Z" },
      ]),
    );
    expect(loadStoredRuns().map((run) => run.id)).toEqual(["new", "old"]);
  });
});

describe("recordRun", () => {
  it("stores a run and returns it first", () => {
    const runs = recordRun({ id: "abc", projectName: "pocket-notes" });
    expect(runs).toHaveLength(1);
    expect(runs[0]).toMatchObject({ id: "abc", projectName: "pocket-notes" });
    expect(loadStoredRuns()).toEqual(runs);
  });

  it("re-recording the same run keeps one entry", () => {
    recordRun({ id: "abc", projectName: "pocket-notes" });
    const runs = recordRun({ id: "abc", projectName: "pocket-notes" });
    expect(runs).toHaveLength(1);
  });
});

describe("removeStoredRun", () => {
  it("drops only the named run", () => {
    recordRun({ id: "a", projectName: "A" });
    recordRun({ id: "b", projectName: "B" });
    const runs = removeStoredRun("a");
    expect(runs.map((run) => run.id)).toEqual(["b"]);
  });
});

describe("mergeRunHistory", () => {
  const local = (id: string, createdAt: string, projectName = id) => ({ id, projectName, createdAt });

  it("returns this browser's runs alone when there are no account runs", () => {
    const merged = mergeRunHistory([local("a", "2026-11-24T00:00:00Z")]);
    expect(merged).toEqual([
      { id: "a", projectName: "a", createdAt: "2026-11-24T00:00:00Z", isLocal: true },
    ]);
  });

  it("dedupes a run in both lists, keeping the account data and this browser's time", () => {
    const server = makeRun({ id: "a", project_name: "Renamed", started_at: "2026-11-24T00:00:09Z" });
    const merged = mergeRunHistory([local("a", "2026-11-24T00:00:00Z", "Old name")], [server]);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({
      id: "a",
      projectName: "Renamed",
      createdAt: "2026-11-24T00:00:00Z",
      isLocal: true,
      serverRun: server,
    });
  });

  it("orders the merged list newest first across both sources and timestamp formats", () => {
    const merged = mergeRunHistory(
      [local("local-new", "2026-11-25T12:00:00.000Z"), local("local-old", "2026-11-20T00:00:00.000Z")],
      [
        makeRun({ id: "server-newest", started_at: "2026-11-26T08:00:00.123456+00:00" }),
        makeRun({ id: "server-mid", started_at: "2026-11-22T00:00:00Z" }),
      ],
    );
    expect(merged.map((item) => item.id)).toEqual([
      "server-newest",
      "local-new",
      "server-mid",
      "local-old",
    ]);
  });

  it("puts an account run that has not started yet at the top", () => {
    const merged = mergeRunHistory(
      [local("local", "2026-11-25T00:00:00Z")],
      [makeRun({ id: "queued", status: "queued", started_at: null, finished_at: null })],
    );
    expect(merged.map((item) => item.id)).toEqual(["queued", "local"]);
    expect(merged[0]?.createdAt).toBeNull();
  });

  it("ignores a run id the account list repeats", () => {
    const merged = mergeRunHistory([], [makeRun({ id: "a" }), makeRun({ id: "a" })]);
    expect(merged).toHaveLength(1);
  });
});
