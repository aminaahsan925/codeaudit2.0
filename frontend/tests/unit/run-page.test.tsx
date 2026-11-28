import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AUTO_OPEN_DELAY_MS, RunPageContent } from "@/app/(app)/audits/[id]/run-page-content";
import type { AuditRun } from "@/lib/api";

import { makeRun, RUN_ID } from "./fixtures";
import { renderWithQueryClient } from "./test-utils";

const NEW_RUN_ID = "99999999-9999-4999-8999-999999999999";
const NOT_STORED =
  "The uploaded code for this run is no longer stored. Start a new audit and upload the zip again.";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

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

const isRerun = (req: Request) => req.method === "POST" && req.url.endsWith(`/api/runs/${RUN_ID}/rerun`);

/** A running run that checked in just now. */
function runningRun(overrides: Partial<AuditRun> = {}): AuditRun {
  const now = new Date().toISOString();
  return makeRun({
    status: "running",
    started_at: now,
    heartbeat_at: now,
    finished_at: null,
    verdict: null,
    risk_score: null,
    ...overrides,
  });
}

function failedRun(overrides: Partial<AuditRun> = {}): AuditRun {
  return makeRun({ status: "failed", verdict: null, risk_score: null, ...overrides });
}

/** The pipeline row for a stage label. */
function stageRow(label: string) {
  const list = screen.getByRole("list", { name: "Audit stages" });
  const row = within(list).getByText(label).closest("li");
  if (!row) throw new Error(`No stage row for ${label}`);
  return row;
}

beforeEach(() => {
  router.push.mockReset();
  router.replace.mockReset();
  document.title = "Audit run | LaunchAudit";
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("RunPageContent while running", () => {
  it("shows a pipeline with the running stage and the progress percent", async () => {
    stubFetch(async () => json(runningRun({ progress: 45 })));
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 1, name: "pocket-notes" })).toBeVisible(),
    );
    expect(screen.getAllByText("Running").length).toBeGreaterThan(0);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "45");
    expect(screen.getByText(/This page updates on its own/)).toBeVisible();
    expect(screen.getByText(/Running for \d+ s/)).toBeVisible();
    expect(document.title).toBe("pocket-notes audit: in progress | LaunchAudit");

    expect(stageRow("Get the code")).toHaveTextContent("Done");
    expect(stageRow("Scan the code")).toHaveTextContent("Done");
    expect(stageRow("Check the live site")).toHaveTextContent("Running");
    expect(stageRow("Walk the login journey")).toHaveTextContent("Waiting");
    expect(screen.queryByText("Taking longer than usual")).not.toBeInTheDocument();
    expect(screen.queryByText("This audit seems stuck")).not.toBeInTheDocument();
    // No severity counts on the run, so none are shown.
    expect(screen.queryByText(/Critical|High|Medium|Low/)).not.toBeInTheDocument();
  });

  it("says when a run is taking longer than usual and what is still running", async () => {
    stubFetch(async () =>
      json(
        runningRun({
          progress: 15,
          started_at: new Date(Date.now() - 4 * 60 * 1000).toISOString(),
        }),
      ),
    );
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const notice = await screen.findByRole("region", { name: "Taking longer than usual" });
    expect(notice).toHaveTextContent("Still running: Scan the code.");
    expect(screen.queryByText("This audit seems stuck")).not.toBeInTheDocument();
  });

  it("says the live site was not checked when the domain is not verified", async () => {
    stubFetch(async () => json(runningRun({ progress: 80, domain_verified: false })));
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() => expect(stageRow("Check the live site")).toHaveTextContent("Skipped"));
    expect(stageRow("Check the live site")).toHaveTextContent(
      "Live site not checked: domain not verified.",
    );
    expect(stageRow("Check the live site")).not.toHaveTextContent("Done");
    expect(stageRow("Walk the login journey")).toHaveTextContent(
      "Login journey not run: domain not verified.",
    );
  });

  it("does not call a passed live stage done before the server reports it", async () => {
    stubFetch(async () => json(runningRun({ progress: 90, domain_verified: true })));
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() => expect(stageRow("Check the live site")).toHaveTextContent("Ran"));
    expect(stageRow("Check the live site")).not.toHaveTextContent("Done");
    expect(stageRow("Check the live site")).toHaveTextContent(
      "Whether it reached the site shows when the audit finishes.",
    );
  });

  it("keeps the run on screen when one poll fails", async () => {
    let calls = 0;
    stubFetch(async () => {
      calls += 1;
      if (calls === 1) return json(runningRun({ progress: 40 }));
      throw new TypeError("Failed to fetch");
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await screen.findByRole("heading", { level: 1, name: "pocket-notes" });
    await waitFor(() => expect(calls).toBeGreaterThan(1), { timeout: 4_000 });
    expect(screen.getByRole("heading", { level: 1, name: "pocket-notes" })).toBeVisible();
    expect(screen.queryByText("The run could not be loaded")).not.toBeInTheDocument();
    expect(screen.queryByText("This audit seems stuck")).not.toBeInTheDocument();
  });
});

describe("RunPageContent when an audit seems stuck", () => {
  it("shows the stuck notice with Run again, and keeps polling until the server fails it", async () => {
    const quiet = new Date(Date.now() - 4 * 60 * 1000).toISOString();
    let calls = 0;
    stubFetch(async (req) => {
      if (isRerun(req)) return json(runningRun({ id: NEW_RUN_ID, status: "queued" }), 201);
      calls += 1;
      if (calls === 1) {
        return json(runningRun({ progress: 40, started_at: quiet, heartbeat_at: quiet }));
      }
      return json(
        failedRun({
          progress: 40,
          started_at: quiet,
          error: "The audit stopped responding and was stopped. Run it again.",
        }),
      );
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const notice = await screen.findByRole("region", { name: "This audit seems stuck" });
    expect(notice).toHaveTextContent("The audit has not reported back for 4 min.");
    expect(within(notice).getByRole("button", { name: "Run again" })).toBeVisible();
    expect(screen.getByText("Not responding")).toBeVisible();
    expect(screen.queryByText("Taking longer than usual")).not.toBeInTheDocument();

    // The next poll sees the run the server marked failed.
    const alert = await screen.findByRole("alert", {}, { timeout: 4_000 });
    expect(alert).toHaveTextContent("The audit stopped responding and was stopped. Run it again.");
    expect(screen.queryByText("This audit seems stuck")).not.toBeInTheDocument();
  });

  it("starts a new run from the stuck notice", async () => {
    const quiet = new Date(Date.now() - 5 * 60 * 1000).toISOString();
    const fetchFn = stubFetch(async (req) => {
      if (isRerun(req)) return json(runningRun({ id: NEW_RUN_ID, status: "queued" }), 201);
      return json(runningRun({ progress: 15, started_at: quiet, heartbeat_at: quiet }));
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const notice = await screen.findByRole("region", { name: "This audit seems stuck" });
    fireEvent.click(within(notice).getByRole("button", { name: "Run again" }));

    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/audits/${NEW_RUN_ID}`));
    expect(fetchFn.mock.calls.some(([req]) => isRerun(req))).toBe(true);
  });

  it("says the audit seems stuck when polls keep failing", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    stubFetch(async () => {
      calls += 1;
      if (calls === 1) return json(runningRun({ progress: 40 }));
      throw new TypeError("Failed to fetch");
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);
    await screen.findByRole("heading", { level: 1, name: "pocket-notes" });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(25_000);
    });

    const notice = await screen.findByRole("region", { name: "This audit seems stuck" });
    expect(notice).toHaveTextContent("This page cannot reach LaunchAudit right now");
    expect(within(notice).getByRole("button", { name: "Run again" })).toBeVisible();
    // Still polling: more calls keep going out.
    const before = calls;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    expect(calls).toBeGreaterThan(before);
  });
});

describe("RunPageContent when finished", () => {
  it("reveals the verdict, then opens the report on its own", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    stubFetch(async () => json(makeRun({ status: "succeeded", journey_ran: true })));
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() => expect(screen.getByText("Audit complete")).toBeVisible());
    // The verdict pops in through motion, which jsdom never runs, so check presence.
    expect(screen.getByText("Fix first")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the report" })).toHaveAttribute(
      "href",
      `/reports/${RUN_ID}`,
    );
    expect(screen.getByText(/Opening the report/)).toBeVisible();
    expect(stageRow("Write the report")).toHaveTextContent("Done");
    expect(stageRow("Check the live site")).toHaveTextContent("Done");
    expect(screen.queryByText("Not checked in this audit")).not.toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(AUTO_OPEN_DELAY_MS + 50);
    });
    expect(router.replace).toHaveBeenCalledWith(`/reports/${RUN_ID}`);
  });

  it("lists what was not checked, with the reason, on a finished run", async () => {
    stubFetch(async () =>
      json(
        makeRun({
          status: "succeeded",
          domain_verified: false,
          live_checked: false,
          live_skipped_reason: "domain_not_verified",
          journey_ran: false,
          journey_skipped_reason: "domain_not_verified",
        }),
      ),
    );
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const done = await screen.findByRole("region", { name: "Audit complete" });
    expect(within(done).getByText("Not checked in this audit")).toBeVisible();
    expect(within(done).getByText("Live site not checked: domain not verified.")).toBeVisible();
    expect(within(done).getByText("Login journey not run: domain not verified.")).toBeVisible();
    // The shared fix is said once, not once per skipped stage.
    expect(
      within(done).getAllByText("Verify that you own the domain, then run the audit again."),
    ).toHaveLength(1);
    expect(stageRow("Check the live site")).toHaveTextContent("Skipped");
    expect(stageRow("Check the live site")).not.toHaveTextContent("Done");
  });

  it("stays on the page when the person presses a key first", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    stubFetch(async () => json(makeRun({ status: "succeeded" })));
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() => expect(screen.getByText("Audit complete")).toBeVisible());
    fireEvent.keyDown(document.body, { key: "Tab" });
    act(() => {
      vi.advanceTimersByTime(AUTO_OPEN_DELAY_MS * 2);
    });
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.queryByText(/Opening the report/)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the report" })).toBeVisible();
  });
});

describe("RunPageContent when failed", () => {
  it("shows the server's error, the failed stage and Run again", async () => {
    stubFetch(async () =>
      json(failedRun({ progress: 5, error: "Could not clone the repo: repository not found." })),
    );
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("This audit failed")).toBeVisible();
    expect(
      within(alert).getByText("Could not clone the repo: repository not found."),
    ).toBeVisible();
    expect(alert).toHaveTextContent("It stopped at Get the code.");
    expect(alert).toHaveTextContent("Check that the GitHub repo is public");
    expect(within(alert).getByRole("button", { name: "Run again" })).toBeVisible();
    expect(within(alert).getByRole("link", { name: "Start a new audit" })).toHaveAttribute(
      "href",
      "/audits/new",
    );
    expect(stageRow("Get the code")).toHaveTextContent("Failed");
    expect(stageRow("Scan the code")).toHaveTextContent("Not run");
    expect(document.title).toBe("pocket-notes audit: failed | LaunchAudit");
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("shows server stop messages as they are, without a second hint", async () => {
    stubFetch(async () =>
      json(
        failedRun({
          progress: 40,
          error: "The audit was interrupted by a server restart. Run it again.",
        }),
      ),
    );
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const alert = await screen.findByRole("alert");
    expect(
      within(alert).getByText("The audit was interrupted by a server restart. Run it again."),
    ).toBeVisible();
    expect(alert).toHaveTextContent("It stopped at Check the live site.");
    expect(alert).not.toHaveTextContent("Check that the live site is up");
  });

  it("runs the audit again and opens the new run", async () => {
    const fetchFn = stubFetch(async (req) => {
      if (isRerun(req)) return json(runningRun({ id: NEW_RUN_ID, status: "queued" }), 201);
      return json(failedRun({ progress: 15, error: "The audit took too long and was stopped." }));
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const alert = await screen.findByRole("alert");
    fireEvent.click(within(alert).getByRole("button", { name: "Run again" }));

    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/audits/${NEW_RUN_ID}`));
    expect(fetchFn.mock.calls.filter(([req]) => isRerun(req))).toHaveLength(1);
  });

  it("shows why Run again failed when the uploaded zip is no longer stored", async () => {
    stubFetch(async (req) => {
      if (isRerun(req)) {
        return json({ error: { code: "bad_request", message: NOT_STORED } }, 400);
      }
      return json(failedRun({ repo_url: null, progress: 15, error: "The audit took too long and was stopped." }));
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    const alert = await screen.findByRole("alert");
    fireEvent.click(within(alert).getByRole("button", { name: "Run again" }));

    await waitFor(() =>
      expect(alert).toHaveTextContent(`Could not run it again: ${NOT_STORED}`),
    );
    expect(within(alert).getByText("Start a new audit and upload the zip again.")).toBeVisible();
    expect(within(alert).getByRole("link", { name: "Start a new audit" })).toBeVisible();
    expect(router.push).not.toHaveBeenCalled();
  });
});

describe("RunPageContent when the run cannot be shown", () => {
  it("shows a not-found state and title for an unknown or someone else's run", async () => {
    stubFetch(async () =>
      json({ error: { code: "not_found", message: "Audit run not found." } }, 404),
    );
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 1, name: "Audit not found" })).toBeVisible(),
    );
    expect(screen.getByText("There is no audit at this link")).toBeVisible();
    expect(screen.getByText(/belongs to another account/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Run an audit" })).toHaveAttribute("href", "/audits/new");
    expect(document.title).toBe("Audit not found | LaunchAudit");
  });

  it("shows a retryable error when the API fails", async () => {
    stubFetch(async () => {
      throw new TypeError("Failed to fetch");
    });
    renderWithQueryClient(<RunPageContent runId={RUN_ID} />);

    await waitFor(() =>
      expect(screen.getByText("The run could not be loaded")).toBeVisible(),
    );
    expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
  });
});
