import { describe, expect, it } from "vitest";

import { artifactUrl, resolveScreenshotUrl } from "@/lib/artifacts";

import { RUN_ID } from "./fixtures";

describe("artifactUrl", () => {
  it("builds a same-origin artifact path", () => {
    expect(artifactUrl(RUN_ID, "signup.png")).toBe(
      `/api/runs/${RUN_ID}/artifacts/signup.png`,
    );
  });
});

describe("resolveScreenshotUrl", () => {
  it("resolves a bare filename against the run's artifacts", () => {
    expect(resolveScreenshotUrl(RUN_ID, "signup.png")).toBe(
      `/api/runs/${RUN_ID}/artifacts/signup.png`,
    );
  });

  it("keeps a same-origin API path as is", () => {
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${RUN_ID}/artifacts/checkout.png`),
    ).toBe(`/api/runs/${RUN_ID}/artifacts/checkout.png`);
  });

  it("passes an absolute URL through unchanged", () => {
    expect(resolveScreenshotUrl(RUN_ID, "https://cdn.example.com/a.png")).toBe(
      "https://cdn.example.com/a.png",
    );
  });

  it.each([null, undefined, "", "   "])("returns null for %j", (value) => {
    expect(resolveScreenshotUrl(RUN_ID, value)).toBeNull();
  });

  it("rejects path traversal in a bare filename", () => {
    expect(resolveScreenshotUrl(RUN_ID, "../secret.png")).toBeNull();
    expect(resolveScreenshotUrl(RUN_ID, "sub/dir.png")).toBeNull();
  });

  it("rejects path traversal in an API path", () => {
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${RUN_ID}/../../auth/me`),
    ).toBeNull();
    expect(resolveScreenshotUrl(RUN_ID, String.raw`/api/runs/x\y.png`)).toBeNull();
  });
});
