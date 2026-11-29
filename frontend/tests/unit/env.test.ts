import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

async function loadEnv() {
  vi.resetModules();
  return import("@/lib/env");
}

beforeEach(() => {
  vi.unstubAllEnvs();
});
afterEach(() => {
  vi.unstubAllEnvs();
});

describe("env", () => {
  it("reads NODE_ENV and needs no public API URL", async () => {
    vi.stubEnv("NODE_ENV", "development");
    const { env, isDevelopment, isProduction } = await loadEnv();
    expect(env.NODE_ENV).toBe("development");
    // Same-origin API: the deprecated base is always empty, so callers build /api/... paths.
    expect(env.NEXT_PUBLIC_API_BASE_URL).toBe("");
    expect(isDevelopment).toBe(true);
    expect(isProduction).toBe(false);
  });

  it("loads in production without any API variable (the browser never needs one)", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("BACKEND_URL", "");
    const { env, isProduction } = await loadEnv();
    expect(env.NODE_ENV).toBe("production");
    expect(isProduction).toBe(true);
  });

  it("rejects an unknown NODE_ENV", async () => {
    vi.stubEnv("NODE_ENV", "staging");
    await expect(loadEnv()).rejects.toThrow(/NODE_ENV/);
  });
});

describe("serverEnv (BACKEND_URL)", () => {
  it("accepts an origin and strips trailing slashes", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("BACKEND_URL", "https://api.example.com//");
    const { serverEnv } = await loadEnv();
    expect(serverEnv()).toEqual({ BACKEND_URL: "https://api.example.com" });
  });

  it("accepts a plain http origin with a port (internal networks)", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("BACKEND_URL", "http://backend:8000");
    const { serverEnv } = await loadEnv();
    expect(serverEnv().BACKEND_URL).toBe("http://backend:8000");
  });

  it.each(["development", "test"])("defaults to localhost:8000 in %s", async (nodeEnv) => {
    vi.stubEnv("NODE_ENV", nodeEnv);
    vi.stubEnv("BACKEND_URL", "");
    const { serverEnv } = await loadEnv();
    expect(serverEnv().BACKEND_URL).toBe("http://localhost:8000");
  });

  it("falls back to the default API in production and warns, naming the var", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("BACKEND_URL", "  ");
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "");
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { serverEnv, DEFAULT_PRODUCTION_BACKEND_URL } = await loadEnv();
    expect(serverEnv()).toEqual({ BACKEND_URL: DEFAULT_PRODUCTION_BACKEND_URL });
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("BACKEND_URL is not set"));
    warn.mockRestore();
  });

  it.each([
    "not a url",
    "ftp://example.com",
    "javascript:alert(1)",
    "/relative",
    "https://api.example.com/api",
    "https://api.example.com/?x=1",
  ])("rejects %s naming the variable", async (value) => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("BACKEND_URL", value);
    const { serverEnv } = await loadEnv();
    expect(() => serverEnv()).toThrow(/BACKEND_URL/);
  });

  it("parseServerEnv takes explicit input", async () => {
    const { parseServerEnv } = await loadEnv();
    expect(
      parseServerEnv({ NODE_ENV: "test", BACKEND_URL: "https://x.example.com/" }),
    ).toEqual({ BACKEND_URL: "https://x.example.com" });
  });

  it("parseServerEnv falls back to the old NEXT_PUBLIC_API_BASE_URL name", async () => {
    const { parseServerEnv } = await loadEnv();
    expect(
      parseServerEnv({ NODE_ENV: "production", NEXT_PUBLIC_API_BASE_URL: "https://api.example.com" }),
    ).toEqual({ BACKEND_URL: "https://api.example.com" });
    expect(
      parseServerEnv({
        NODE_ENV: "production",
        BACKEND_URL: "https://new.example.com",
        NEXT_PUBLIC_API_BASE_URL: "https://old.example.com",
      }),
    ).toEqual({ BACKEND_URL: "https://new.example.com" });
  });
});
