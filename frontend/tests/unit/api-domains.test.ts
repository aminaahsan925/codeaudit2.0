import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  checkDomainVerification,
  requestDomainVerification,
} from "@/lib/api";

const FILE_URL = "https://app.example.com/.well-known/launchaudit-verification.txt";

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

describe("requestDomainVerification", () => {
  it("posts the live URL as JSON and returns the server-issued ticket", async () => {
    const ticket = {
      host: "app.example.com",
      token: "la-verify-abc",
      file_url: FILE_URL,
      expires_at: "2026-12-06T00:00:00Z",
      verified: false,
    };
    const fetchMock = stubFetch(async () => json(ticket));

    await expect(
      requestDomainVerification("  https://app.example.com/dashboard  "),
    ).resolves.toEqual(ticket);

    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe("/api/domains/verification");
    expect(req.method).toBe("POST");
    expect(req.headers.get("content-type")).toMatch(/application\/json/);
    expect(await req.json()).toEqual({ url: "https://app.example.com/dashboard" });
  });

  it("sends the CSRF header, since it is a write", async () => {
    setCookie("launchaudit_csrf", "tok-123");
    const fetchMock = stubFetch(async () =>
      json({
        host: "app.example.com",
        token: "la-verify-abc",
        file_url: FILE_URL,
        expires_at: null,
        verified: true,
      }),
    );

    await requestDomainVerification("https://app.example.com");

    expect(fetchMock.mock.calls[0]![0].headers.get("X-CSRF-Token")).toBe("tok-123");
  });

  it("surfaces a 400 as an ApiError with the backend message", async () => {
    stubFetch(async () =>
      json({ error: { code: "bad_request", message: "Enter a valid http(s) live URL." } }, 400),
    );

    const error = await requestDomainVerification("https://app.example.com").catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(400);
    expect((error as ApiError).message).toBe("Enter a valid http(s) live URL.");
  });
});

describe("checkDomainVerification", () => {
  it("posts to the check endpoint and returns whether the file holds the token", async () => {
    const status = {
      host: "app.example.com",
      file_url: FILE_URL,
      verified: true,
      verified_at: "2026-11-29T10:00:00Z",
    };
    const fetchMock = stubFetch(async () => json(status));

    await expect(checkDomainVerification("https://app.example.com")).resolves.toEqual(status);

    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe("/api/domains/verification/check");
    expect(req.method).toBe("POST");
    expect(await req.json()).toEqual({ url: "https://app.example.com" });
  });

  it("reports an unverified host without throwing", async () => {
    stubFetch(async () =>
      json({ host: "app.example.com", file_url: FILE_URL, verified: false, verified_at: null }),
    );

    await expect(checkDomainVerification("https://app.example.com")).resolves.toMatchObject({
      verified: false,
      verified_at: null,
    });
  });
});
