import { describe, expect, it } from "vitest";

import { artifactUrl, resolveScreenshotUrl } from "@/lib/artifacts";

import { PREVIOUS_RUN_ID, RUN_ID, SHARE_TOKEN } from "./fixtures";

describe("artifactUrl", () => {
  it("builds a relative artifact path", () => {
    expect(artifactUrl(RUN_ID, "signup.png")).toBe(
      `/api/runs/${RUN_ID}/artifacts/signup.png`,
    );
  });

  it("adds the share token as ?token=", () => {
    expect(artifactUrl(RUN_ID, "signup.png", SHARE_TOKEN)).toBe(
      `/api/runs/${RUN_ID}/artifacts/signup.png?token=${SHARE_TOKEN}`,
    );
  });

  it("encodes the token", () => {
    expect(artifactUrl(RUN_ID, "signup.png", "a b&c")).toBe(
      `/api/runs/${RUN_ID}/artifacts/signup.png?token=a%20b%26c`,
    );
  });
});

describe("resolveScreenshotUrl", () => {
  it("resolves a bare filename against the run's artifacts", () => {
    expect(resolveScreenshotUrl(RUN_ID, "signup.png")).toBe(
      `/api/runs/${RUN_ID}/artifacts/signup.png`,
    );
  });

  it("keeps a relative artifact path as is for the owner", () => {
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${RUN_ID}/artifacts/checkout.png`),
    ).toBe(`/api/runs/${RUN_ID}/artifacts/checkout.png`);
  });

  it("appends the share token to filenames and artifact paths on the shared view", () => {
    expect(resolveScreenshotUrl(RUN_ID, "step-01-signup.png", SHARE_TOKEN)).toBe(
      `/api/runs/${RUN_ID}/artifacts/step-01-signup.png?token=${SHARE_TOKEN}`,
    );
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${RUN_ID}/artifacts/checkout.png`, SHARE_TOKEN),
    ).toBe(`/api/runs/${RUN_ID}/artifacts/checkout.png?token=${SHARE_TOKEN}`);
  });

  it("reduces an absolute URL to this run's relative artifact path", () => {
    expect(
      resolveScreenshotUrl(
        RUN_ID,
        `http://localhost:8000/api/runs/${RUN_ID}/artifacts/checkout.png`,
        SHARE_TOKEN,
      ),
    ).toBe(`/api/runs/${RUN_ID}/artifacts/checkout.png?token=${SHARE_TOKEN}`);
  });

  it("rejects URLs that are not this run's artifacts", () => {
    expect(resolveScreenshotUrl(RUN_ID, "https://cdn.example.com/a.png")).toBeNull();
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${PREVIOUS_RUN_ID}/artifacts/a.png`),
    ).toBeNull();
    expect(resolveScreenshotUrl(RUN_ID, "/api/auth/me")).toBeNull();
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${RUN_ID}/artifacts/a.png?token=x`),
    ).toBeNull();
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
    expect(
      resolveScreenshotUrl(RUN_ID, `/api/runs/${RUN_ID}/artifacts/%2e%2e`),
    ).toBeNull();
    expect(resolveScreenshotUrl(RUN_ID, String.raw`/api/runs/x\y.png`)).toBeNull();
  });
});
