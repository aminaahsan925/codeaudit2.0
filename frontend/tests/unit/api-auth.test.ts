import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  demoLogin,
  getMe,
  getProviders,
  googleLoginUrl,
  logout,
} from "@/lib/api";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stubFetch(impl: (req: Request) => Promise<Response>) {
  const fn = vi.fn(impl);
  vi.stubGlobal("fetch", fn);
  return fn;
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => vi.unstubAllGlobals());

describe("auth API helpers", () => {
  it("getProviders calls /api/auth/providers and parses the flags", async () => {
    const fetchMock = stubFetch(async () =>
      json({ google: true, demo: false }),
    );
    await expect(getProviders()).resolves.toEqual({
      google: true,
      demo: false,
    });
    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe("/api/auth/providers");
    expect(req.method).toBe("GET");
  });

  it("getMe calls /api/auth/me and parses the user", async () => {
    stubFetch(async () =>
      json({
        subject: "amina@example.com",
        email: "amina@example.com",
        name: "Amina",
        picture_url: null,
        demo: false,
      }),
    );
    await expect(getMe()).resolves.toEqual({
      subject: "amina@example.com",
      email: "amina@example.com",
      name: "Amina",
      picture_url: null,
      demo: false,
    });
  });

  it("demoLogin posts to /api/auth/demo-login and parses the session", async () => {
    const fetchMock = stubFetch(async () =>
      json({
        demo: true,
        user: {
          id: "00000000-0000-0000-0000-000000000001",
          email: "demo@launchaudit.local",
          name: "Demo User",
          picture_url: null,
          is_demo: true,
        },
      }),
    );
    const session = await demoLogin();
    expect(session).not.toHaveProperty("token");
    expect(session.demo).toBe(true);
    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe("/api/auth/demo-login");
    expect(req.method).toBe("POST");
  });

  it("logout posts to /api/auth/logout", async () => {
    const fetchMock = stubFetch(async () => json({ signed_out: true }));
    await expect(logout()).resolves.toBeUndefined();
    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe("/api/auth/logout");
    expect(req.method).toBe("POST");
  });

  it("googleLoginUrl is the same-origin login redirect path", () => {
    expect(googleLoginUrl()).toBe("/api/auth/google/login");
  });
});

describe("session cookie on API calls", () => {
  it("sends the first-party cookie with every request, same-origin only", async () => {
    const fetchMock = stubFetch(async () =>
      json({ google: false, demo: true }),
    );
    await getProviders();
    const req = fetchMock.mock.calls[0]![0];
    expect(req.credentials).toBe("same-origin");
    expect(new URL(req.url).origin).toBe(window.location.origin);
  });

  it("never sends an Authorization header: the token lives in the cookie", async () => {
    const fetchMock = stubFetch(async () =>
      json({ subject: "dev", email: null, name: null, picture_url: null, demo: false }),
    );
    await getMe();
    const req = fetchMock.mock.calls[0]![0];
    expect(req.headers.get("Authorization")).toBeNull();
  });
});
