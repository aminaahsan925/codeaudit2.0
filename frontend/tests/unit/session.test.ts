import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_SIGNED_IN_PATH,
  notifySessionChanged,
  safeNextPath,
  SESSION_CHANGED_EVENT,
} from "@/lib/session";

describe("session change notification", () => {
  it("dispatches a change event", () => {
    const listener = vi.fn();
    window.addEventListener(SESSION_CHANGED_EVENT, listener);
    notifySessionChanged();
    expect(listener).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_CHANGED_EVENT, listener);
  });
});

describe("safeNextPath", () => {
  it("defaults to the reports list", () => {
    expect(DEFAULT_SIGNED_IN_PATH).toBe("/reports");
    expect(safeNextPath(null)).toBe("/reports");
    expect(safeNextPath(undefined)).toBe("/reports");
    expect(safeNextPath("")).toBe("/reports");
  });

  it.each([
    ["/reports/abc", "/reports/abc"],
    ["/audits/new?repo=x#top", "/audits/new?repo=x#top"],
    ["/", "/"],
  ])("keeps the same-origin path %s", (raw, expected) => {
    expect(safeNextPath(raw)).toBe(expected);
  });

  it.each([
    "https://evil.example/reports",
    "//evil.example",
    "/\\evil.example",
    "\\\\evil.example",
    "/\t/evil.example",
    "javascript:alert(1)",
    "reports",
    "/api/auth/logout",
    "/sign-in?next=/reports",
    "/auth/callback",
  ])("rejects %j", (raw) => {
    expect(safeNextPath(raw)).toBe("/reports");
  });
});
