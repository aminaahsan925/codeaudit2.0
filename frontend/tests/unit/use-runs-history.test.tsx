import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useRunsHistory } from "@/hooks/use-runs-history";
import { RUNS_STORAGE_KEY } from "@/lib/runs-history";

import { makeRun, PREVIOUS_RUN_ID, RUN_ID } from "./fixtures";

const SERVER_ONLY_ID = "55555555-5555-4555-8555-555555555555";
const ME = { subject: "user-1", email: "ada@example.com", name: "Ada", picture_url: null, demo: false };

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const unauthorized = () =>
  json({ error: { code: "unauthorized", message: "Not signed in." } }, 401);

/** Stubs fetch with one handler per API path; anything else is a 404. */
function stubApi(routes: Record<string, () => Response | Promise<Response>>) {
  const fn = vi.fn(async (input: Request) => {
    const { pathname } = new URL(input.url);
    const handler = routes[pathname];
    if (handler) return handler();
    return json({ error: { code: "not_found", message: "Not found." } }, 404);
  });
  vi.stubGlobal("fetch", fn);
  return {
    fn,
    paths: () => fn.mock.calls.map(([request]) => new URL(request.url).pathname),
  };
}

function store(runs: { id: string; projectName: string; createdAt: string }[]) {
  window.localStorage.setItem(RUNS_STORAGE_KEY, JSON.stringify(runs));
}

function makeWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useRunsHistory signed out", () => {
  it("lists this browser's runs with their live status and never asks for the account list", async () => {
    store([{ id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" }]);
    const api = stubApi({
      "/api/auth/me": unauthorized,
      [`/api/runs/${RUN_ID}`]: () => json(makeRun()),
    });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.entries?.[0]?.run?.status).toBe("succeeded"));
    expect(result.current.entries).toHaveLength(1);
    expect(result.current.entries?.[0]).toMatchObject({ projectName: "pocket-notes", isLocal: true });
    expect(result.current.includesAccount).toBe(false);
    expect(result.current.accountProblem).toBeNull();
    expect(api.paths()).not.toContain("/api/runs");
  });

  it("marks an entry as errored when its run cannot be loaded", async () => {
    store([{ id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" }]);
    stubApi({ "/api/auth/me": unauthorized });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.entries?.[0]?.isError).toBe(true));
    expect(result.current.entries?.[0]?.run).toBeUndefined();
  });

  it("returns an empty list when nothing is stored", async () => {
    stubApi({ "/api/auth/me": unauthorized });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });
    await waitFor(() => expect(result.current.entries).toEqual([]));
  });

  it("shows this browser's runs when the API is unreachable", async () => {
    store([{ id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" }]);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    // The run fetch retries once on a network error, a second apart.
    await waitFor(() => expect(result.current.entries?.[0]?.isError).toBe(true), {
      timeout: 4_000,
    });
    expect(result.current.accountProblem).toBeNull();
  });
});

describe("useRunsHistory signed in", () => {
  it("merges account runs with this browser's runs, deduped by id, newest first", async () => {
    store([
      // Also in the account list: one row, with this browser's creation time.
      { id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" },
      // Guest run only this browser knows about.
      { id: PREVIOUS_RUN_ID, projectName: "guest-shop", createdAt: "2026-11-20T00:00:00Z" },
    ]);
    const api = stubApi({
      "/api/auth/me": () => json(ME),
      "/api/runs": () =>
        json([
          makeRun({ id: SERVER_ONLY_ID, project_name: "account-blog", started_at: "2026-11-26T09:00:00Z" }),
          makeRun({ id: RUN_ID, project_name: "pocket-notes" }),
        ]),
      [`/api/runs/${PREVIOUS_RUN_ID}`]: () =>
        json(makeRun({ id: PREVIOUS_RUN_ID, project_name: "guest-shop", status: "failed" })),
    });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.entries?.[2]?.run?.status).toBe("failed"));
    const entries = result.current.entries ?? [];
    expect(entries.map((entry) => entry.projectName)).toEqual([
      "account-blog",
      "pocket-notes",
      "guest-shop",
    ]);
    expect(entries.map((entry) => entry.isLocal)).toEqual([false, true, true]);
    expect(entries[0]?.run?.status).toBe("succeeded");
    expect(entries[0]?.createdAt).toBe("2026-11-26T09:00:00Z");
    expect(result.current.includesAccount).toBe(true);
    expect(result.current.accountProblem).toBeNull();
    // Account runs arrive with the list: only the browser-only run is fetched by id.
    const byId = api.paths().filter((path) => path.startsWith("/api/runs/"));
    expect(byId).toEqual([`/api/runs/${PREVIOUS_RUN_ID}`]);
  });

  it("waits for the account list before listing anything", async () => {
    store([{ id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" }]);
    const pending: { release?: (response: Response) => void } = {};
    stubApi({
      "/api/auth/me": () => json(ME),
      "/api/runs": () =>
        new Promise<Response>((resolve) => {
          pending.release = resolve;
        }),
    });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    await waitFor(() => expect(pending.release).toBeDefined());
    expect(result.current.entries).toBeNull();
    await act(async () => pending.release?.(json([makeRun()])));
    await waitFor(() => expect(result.current.entries).toHaveLength(1));
  });

  it("keeps this browser's runs and reports a failure when the account list fails", async () => {
    store([{ id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" }]);
    const api = stubApi({
      "/api/auth/me": () => json(ME),
      "/api/runs": () =>
        json({ error: { code: "internal_error", message: "Something went wrong." } }, 500),
      [`/api/runs/${RUN_ID}`]: () => json(makeRun()),
    });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    // The account list retries once on a server error, a second apart.
    await waitFor(() => expect(result.current.accountProblem).toBe("failed"), {
      timeout: 4_000,
    });
    await waitFor(() => expect(result.current.entries?.[0]?.run?.status).toBe("succeeded"));
    expect(result.current.entries).toHaveLength(1);
    expect(result.current.includesAccount).toBe(false);

    // Retrying fetches the account list again.
    const before = api.paths().filter((path) => path === "/api/runs").length;
    act(() => result.current.retryAccount());
    await waitFor(() =>
      expect(api.paths().filter((path) => path === "/api/runs").length).toBeGreaterThan(before),
    );
  });

  it("says the session ended when the account list answers 401", async () => {
    stubApi({ "/api/auth/me": () => json(ME), "/api/runs": unauthorized });
    const { result } = renderHook(() => useRunsHistory(), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.accountProblem).toBe("signed-out"));
    expect(result.current.entries).toEqual([]);
  });
});
