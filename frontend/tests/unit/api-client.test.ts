import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, getHealth, logout } from "@/lib/api";
import { readCookie } from "@/lib/api/client";
import { apiErrorFromResponse } from "@/lib/api/errors";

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

/**
 * Rejects like a browser fetch does on abort. Timeouts reject with the signal
 * reason; caller aborts reject with a DOMException from the global realm
 * (jsdom's DOMException differs from Node's, which backs AbortController).
 */
function neverResolving(req: Request): Promise<Response> {
  return new Promise((_, reject) => {
    req.signal.addEventListener("abort", () => {
      const reason: unknown = req.signal.reason;
      reject(
        reason instanceof Error && reason.name === "TimeoutError"
          ? reason
          : new DOMException("The operation was aborted.", "AbortError"),
      );
    });
  });
}

async function catchError(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (e) {
    expect(e).toBeInstanceOf(ApiError);
    return e as ApiError;
  }
  throw new Error("expected promise to reject");
}

function setCookie(name: string, value: string) {
  document.cookie = `${name}=${value}; path=/`;
}

function clearCookie(name: string) {
  document.cookie = `${name}=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
}

afterEach(() => {
  vi.unstubAllGlobals();
  clearCookie("launchaudit_csrf");
});

describe("getHealth", () => {
  it("parses a valid body and calls /api/health", async () => {
    const fetchMock = stubFetch(async () => json({ status: "ok", version: "0.1.0" }));
    await expect(getHealth()).resolves.toEqual({ status: "ok", version: "0.1.0" });
    const req = fetchMock.mock.calls[0]![0];
    const url = new URL(req.url);
    expect(url.pathname).toBe("/api/health");
    // Same-origin: the page's own origin, proxied to the backend by Next.js.
    expect(url.origin).toBe(window.location.origin);
    expect(req.method).toBe("GET");
    expect(req.credentials).toBe("same-origin");
  });

  it("turns a backend error envelope into an ApiError", async () => {
    stubFetch(async () =>
      json({ error: { code: "forbidden", message: "Not allowed here" } }, 403),
    );
    const err = await catchError(getHealth());
    expect(err.code).toBe("forbidden");
    expect(err.message).toBe("Not allowed here");
    expect(err.status).toBe(403);
    expect(err.toJSON()).toEqual({ code: "forbidden", message: "Not allowed here" });
  });

  it("maps an error without an envelope by status", async () => {
    stubFetch(async () => new Response("<html>oops</html>", { status: 503 }));
    const err = await catchError(getHealth());
    expect(err.code).toBe("internal_error");
    expect(err.status).toBe(503);
  });

  it("maps a network failure to network_error", async () => {
    stubFetch(async () => {
      throw new TypeError("Failed to fetch");
    });
    const err = await catchError(getHealth());
    expect(err.code).toBe("network_error");
    expect(err.status).toBeNull();
  });

  it.each([
    [{ status: "down", version: "1" }],
    [{ status: "ok" }],
    [{ status: "ok", version: "" }],
    [{ nope: true }],
  ])("rejects an invalid body %j as invalid_response", async (body) => {
    stubFetch(async () => json(body));
    const err = await catchError(getHealth());
    expect(err.code).toBe("invalid_response");
  });

  it("rejects an empty 200 body as invalid_response", async () => {
    stubFetch(async () => new Response(null, { status: 200 }));
    const err = await catchError(getHealth());
    expect(err.code).toBe("invalid_response");
  });

  it("times out when fetch never resolves", async () => {
    stubFetch(async (req) => neverResolving(req));
    const err = await catchError(getHealth({ timeoutMs: 30 }));
    expect(err.code).toBe("timeout");
  });

  it("reports caller cancellation as aborted, not timeout", async () => {
    const fetchMock = stubFetch(async (req) => neverResolving(req));
    const controller = new AbortController();
    const pending = catchError(
      getHealth({ signal: controller.signal, timeoutMs: 5_000 }),
    );
    // Wait until the request is in flight before aborting: the client
    // setup yields a microtask before fetch runs, so an immediate abort
    // can land before the stub attaches its abort listener.
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    controller.abort();
    const err = await pending;
    expect(err.code).toBe("aborted");
  });
});

describe("CSRF header", () => {
  it("sends X-CSRF-Token from the launchaudit_csrf cookie on writes", async () => {
    setCookie("launchaudit_csrf", "tok-123");
    const fetchMock = stubFetch(async () => json({ signed_out: true }));
    await logout();
    const req = fetchMock.mock.calls[0]![0];
    expect(req.method).toBe("POST");
    expect(req.headers.get("X-CSRF-Token")).toBe("tok-123");
  });

  it("never sends the CSRF header on reads", async () => {
    setCookie("launchaudit_csrf", "tok-123");
    const fetchMock = stubFetch(async () => json({ status: "ok", version: "1" }));
    await getHealth();
    expect(fetchMock.mock.calls[0]![0].headers.get("X-CSRF-Token")).toBeNull();
  });

  it("omits the header when there is no cookie", async () => {
    const fetchMock = stubFetch(async () => json({ signed_out: true }));
    await logout();
    expect(fetchMock.mock.calls[0]![0].headers.get("X-CSRF-Token")).toBeNull();
  });

  it("re-issues the cookie and retries a write once after 403 csrf_failed", async () => {
    setCookie("launchaudit_csrf", "stale");
    let writes = 0;
    const fetchMock = stubFetch(async (req) => {
      const path = new URL(req.url).pathname;
      if (path === "/api/auth/csrf") {
        setCookie("launchaudit_csrf", "fresh");
        return new Response(null, { status: 204 });
      }
      writes += 1;
      if (writes === 1) {
        return json({ error: { code: "csrf_failed", message: "Missing or invalid CSRF token." } }, 403);
      }
      return json({ signed_out: true });
    });
    await expect(logout()).resolves.toBeUndefined();
    const calls = fetchMock.mock.calls.map(([r]) => [r.method, new URL(r.url).pathname]);
    expect(calls).toEqual([
      ["POST", "/api/auth/logout"],
      ["GET", "/api/auth/csrf"],
      ["POST", "/api/auth/logout"],
    ]);
    expect(fetchMock.mock.calls[0]![0].headers.get("X-CSRF-Token")).toBe("stale");
    expect(fetchMock.mock.calls[2]![0].headers.get("X-CSRF-Token")).toBe("fresh");
  });

  it("retries only once and then reports csrf_failed", async () => {
    const fetchMock = stubFetch(async (req) => {
      if (new URL(req.url).pathname === "/api/auth/csrf") {
        return new Response(null, { status: 204 });
      }
      return json({ error: { code: "csrf_failed", message: "Missing or invalid CSRF token." } }, 403);
    });
    const err = await catchError(logout());
    expect(err.code).toBe("csrf_failed");
    expect(err.status).toBe(403);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("does not retry a 403 that is not a CSRF failure", async () => {
    const fetchMock = stubFetch(async () =>
      json({ error: { code: "forbidden", message: "Not yours" } }, 403),
    );
    const err = await catchError(logout());
    expect(err.code).toBe("forbidden");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("readCookie", () => {
  it("reads and decodes one cookie among several", () => {
    setCookie("other", "x");
    setCookie("launchaudit_csrf", "a%3Db");
    expect(readCookie("launchaudit_csrf")).toBe("a=b");
    expect(readCookie("missing")).toBeNull();
    clearCookie("other");
  });
});

describe("apiErrorFromResponse", () => {
  it.each([
    [400, "bad_request"],
    [401, "unauthorized"],
    [404, "not_found"],
    [413, "payload_too_large"],
    [422, "validation_error"],
    [429, "rate_limited"],
    [500, "internal_error"],
    [418, "http_error"],
  ])("maps status %s to %s without a body", (status, code) => {
    const err = apiErrorFromResponse(undefined, new Response(null, { status }));
    expect(err.code).toBe(code);
    expect(err.status).toBe(status);
  });

  it("falls back to the status code for unknown backend codes but keeps the message", () => {
    const err = apiErrorFromResponse(
      { error: { code: "weird", message: "Custom" } },
      new Response(null, { status: 404 }),
    );
    expect(err.code).toBe("not_found");
    expect(err.message).toBe("Custom");
  });
});
