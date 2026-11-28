import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ReportsHistory } from "@/app/(app)/reports/reports-history";
import { formatDateTime } from "@/lib/dates";
import { RUNS_STORAGE_KEY } from "@/lib/runs-history";

import { makeRun, RUN_ID } from "./fixtures";
import { renderWithQueryClient } from "./test-utils";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const unauthorized = () =>
  json({ error: { code: "unauthorized", message: "Not signed in." } }, 401);

/**
 * Stubs fetch. `impl` answers the per-run requests; /api/auth/me answers
 * from `me` (signed out by default) and /api/runs from `list`.
 */
function stubFetch(
  impl: (req: Request) => Promise<Response>,
  {
    me = async () => unauthorized(),
    list = async () => unauthorized(),
  }: { me?: () => Promise<Response>; list?: () => Promise<Response> } = {},
) {
  const fn = vi.fn(async (req: Request) => {
    const { pathname } = new URL(req.url);
    if (pathname === "/api/auth/me") return me();
    if (pathname === "/api/runs") return list();
    return impl(req);
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

const ME = { subject: "user-1", email: "ada@example.com", name: "Ada", picture_url: null, demo: false };
const ACCOUNT_RUN_ID = "55555555-5555-4555-8555-555555555555";

function storeRuns() {
  window.localStorage.setItem(
    RUNS_STORAGE_KEY,
    JSON.stringify([
      { id: RUN_ID, projectName: "pocket-notes", createdAt: "2026-11-24T00:00:00Z" },
    ]),
  );
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => vi.unstubAllGlobals());

describe("ReportsHistory", () => {
  it("shows the empty state when nothing is stored", async () => {
    stubFetch(async () => json({}, 404));
    renderWithQueryClient(<ReportsHistory />);
    await waitFor(() => expect(screen.getByText("No reports yet")).toBeVisible());
    expect(screen.getByRole("link", { name: "Run an audit" })).toHaveAttribute(
      "href",
      "/audits/new",
    );
    expect(screen.getByRole("link", { name: "See an example report" })).toHaveAttribute(
      "href",
      "/#example",
    );
  });

  it("shows the stored name with skeleton cells while a run loads", async () => {
    storeRuns();
    stubFetch(() => new Promise<Response>(() => {}));
    renderWithQueryClient(<ReportsHistory />);

    // Three placeholder rows show until sign-in state is known, then the stored run.
    await waitFor(() =>
      expect(
        within(screen.getByRole("list", { name: "Reports" })).getAllByRole("listitem"),
      ).toHaveLength(1),
    );
    const list = screen.getByRole("list", { name: "Reports" });
    const row = within(list).getByRole("listitem");
    expect(row).toHaveTextContent("pocket-notes, loading");
    expect(row.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(0);
    expect(within(list).queryByRole("link")).not.toBeInTheDocument();
  });

  it("lists stored runs with their live status", async () => {
    storeRuns();
    stubFetch(async () => json(makeRun()));
    renderWithQueryClient(<ReportsHistory />);

    const link = await screen.findByRole("link", {
      name: "View the Launch Report for pocket-notes",
    });
    expect(screen.getByText("Finished")).toBeVisible();
    expect(screen.getByText("Fix first")).toBeVisible();
    expect(screen.getByText("4.3")).toBeVisible();
    expect(link).toHaveAttribute("href", `/reports/${RUN_ID}`);
    // The whole row is the link: name, verdict, score, date and status sit inside it.
    const date = formatDateTime("2026-11-24T00:00:00Z");
    for (const text of ["pocket-notes", "Fix first", "4.3", date ?? "", "Finished"]) {
      expect(within(link).getByText(text)).toBeVisible();
    }
    expect(link).toHaveAccessibleDescription(
      `Finished. Verdict Fix first. Risk score 4.3 out of 10. ${date}.`,
    );
  });

  it("links an active run to its progress page", async () => {
    storeRuns();
    stubFetch(async () => json(makeRun({ status: "running", progress: 60 })));
    renderWithQueryClient(<ReportsHistory />);

    await waitFor(() =>
      expect(
        screen.getByRole("link", { name: "Follow the audit for pocket-notes" }),
      ).toHaveAttribute("href", `/audits/${RUN_ID}`),
    );
    expect(screen.getByText(/60% complete/)).toBeVisible();
  });

  it("marks an unloadable run and lets it be removed", async () => {
    const user = userEvent.setup();
    storeRuns();
    stubFetch(async () =>
      json({ error: { code: "not_found", message: "Audit run not found." } }, 404),
    );
    renderWithQueryClient(<ReportsHistory />);

    await waitFor(() =>
      expect(screen.getByText(/This run could not be loaded/)).toBeVisible(),
    );
    await user.click(screen.getByRole("button", { name: "Remove from history" }));
    await waitFor(() => expect(screen.getByText("No reports yet")).toBeVisible());
    expect(window.localStorage.getItem(RUNS_STORAGE_KEY)).toBe("[]");
  });

  it("tells a signed-out user only this browser's audits are listed, with a sign-in link", async () => {
    storeRuns();
    const fetchMock = stubFetch(async () => json(makeRun()));
    renderWithQueryClient(<ReportsHistory />);

    await screen.findByRole("link", { name: "View the Launch Report for pocket-notes" });
    expect(screen.getByText(/Only audits run in this browser are listed/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in");
    const paths = fetchMock.mock.calls.map(([req]) => new URL(req.url).pathname);
    expect(paths).not.toContain("/api/runs");
  });

  it("lists a signed-in user's account runs merged with this browser's runs", async () => {
    storeRuns();
    stubFetch(async () => json(makeRun()), {
      me: async () => json(ME),
      list: async () =>
        json([
          makeRun({
            id: ACCOUNT_RUN_ID,
            project_name: "account-blog",
            status: "running",
            progress: 40,
            verdict: null,
            risk_score: null,
            started_at: "2026-11-26T09:00:00Z",
            finished_at: null,
          }),
          makeRun(),
        ]),
    });
    renderWithQueryClient(<ReportsHistory />);

    const list = await screen.findByRole("list", { name: "Reports" });
    await waitFor(() => expect(within(list).getAllByRole("link")).toHaveLength(2));
    const [first, second] = within(list).getAllByRole("link");
    expect(first).toHaveAccessibleName("Follow the audit for account-blog");
    expect(first).toHaveAttribute("href", `/audits/${ACCOUNT_RUN_ID}`);
    expect(second).toHaveAccessibleName("View the Launch Report for pocket-notes");
    expect(screen.getByText(/saved to your account and any run in this browser/)).toBeVisible();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("keeps this browser's runs and shows a notice when the account list fails", async () => {
    const user = userEvent.setup();
    storeRuns();
    let listCalls = 0;
    stubFetch(async () => json(makeRun()), {
      me: async () => json(ME),
      list: async () => {
        listCalls += 1;
        return json({ error: { code: "internal_error", message: "Something went wrong." } }, 500);
      },
    });
    renderWithQueryClient(<ReportsHistory />);

    // The account list retries once on a server error, a second apart.
    const notice = await screen.findByRole("status", {}, { timeout: 4_000 });
    expect(notice).toHaveTextContent("Your account's reports could not be loaded");
    expect(
      await screen.findByRole("link", { name: "View the Launch Report for pocket-notes" }),
    ).toBeVisible();

    // Signed in: no "Sign in" hint under the list, the notice covers it.
    expect(screen.queryByText(/Only audits run in this browser are listed\./)).not.toBeInTheDocument();

    const before = listCalls;
    await user.click(within(notice).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(listCalls).toBeGreaterThan(before));
  });

  it("asks to sign in again when the session ended", async () => {
    stubFetch(async () => json(makeRun()), {
      me: async () => json(ME),
      list: async () => unauthorized(),
    });
    renderWithQueryClient(<ReportsHistory />);

    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent("Your session has ended");
    expect(within(notice).getByRole("link", { name: "Sign in again" })).toHaveAttribute(
      "href",
      "/sign-in",
    );
    expect(screen.getByText("No reports yet")).toBeVisible();
  });
});
