import { expect, test, type Page, type Request, type Route } from "@playwright/test";

import { NEW_RUN_ID, runPayload, RUN_ID } from "./fixtures";

// New routes compile on first hit in dev; allow extra time for that.
test.setTimeout(60_000);

/** Mirrors the real API's CORS headers (credentialed, so no "*"). */
function corsHeaders(request: Request): Record<string, string> {
  return {
    "access-control-allow-origin": request.headers()["origin"] ?? "http://localhost:3000",
    "access-control-allow-credentials": "true",
    "access-control-allow-methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
    "access-control-allow-headers": "Authorization, Content-Type, X-CSRF-Token",
    vary: "Origin",
  };
}

function jsonResponse(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers: corsHeaders(route.request()),
    body: JSON.stringify(body),
  });
}

/** The run fields the progress page reads, on top of the shared fixture. */
function run(overrides: Record<string, unknown> = {}) {
  return runPayload({
    heartbeat_at: new Date().toISOString(),
    code_checked: true,
    live_checked: true,
    journey_ran: true,
    live_skipped_reason: null,
    journey_skipped_reason: null,
    ...overrides,
  });
}

function runningRun(overrides: Record<string, unknown> = {}) {
  const now = new Date().toISOString();
  return run({
    status: "running",
    started_at: now,
    heartbeat_at: now,
    finished_at: null,
    verdict: null,
    risk_score: null,
    ...overrides,
  });
}

/** Answers GET /api/runs/{RUN_ID} with each payload in turn, then keeps the last. */
async function mockRunSequence(page: Page, payloads: unknown[]) {
  let calls = 0;
  await page.route(`**/api/runs/${RUN_ID}`, (route) => {
    const body = payloads[Math.min(calls, payloads.length - 1)];
    calls += 1;
    return jsonResponse(route, body);
  });
}

/** The pipeline row for a stage label. */
function stageRow(page: Page, label: string) {
  return page
    .getByRole("list", { name: "Audit stages" })
    .getByRole("listitem")
    .filter({ hasText: label });
}

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.route("**/api/health", (route) =>
    jsonResponse(route, { status: "ok", version: "0.1.0" }),
  );
});

test("a running audit updates on its own until it succeeds", async ({ page }) => {
  await mockRunSequence(page, [
    runningRun({ progress: 15 }),
    runningRun({ progress: 40 }),
    run({ status: "succeeded", progress: 100 }),
  ]);

  await page.goto(`/audits/${RUN_ID}`);
  await expect(page.getByRole("heading", { level: 1, name: "pocket-notes" })).toBeVisible();
  await expect(page.getByRole("progressbar")).toHaveAttribute("aria-valuenow", /15|40/);
  await expect(stageRow(page, "Get the code")).toContainText("Done");

  await expect(page.getByText("Audit complete")).toBeVisible({ timeout: 15_000 });
  // Any key stops the report from opening on its own, so the page can be checked.
  await page.keyboard.press("Shift");
  await expect(page.getByRole("link", { name: "Open the report" })).toBeVisible();
  await expect(stageRow(page, "Check the live site")).toContainText("Done");
  await expect(stageRow(page, "Write the report")).toContainText("Done");
  await expect(page).toHaveTitle("pocket-notes audit: finished | LaunchAudit");
});

test("a failed audit shows the server's message and Run again", async ({ page }) => {
  await mockRunSequence(page, [
    run({
      status: "failed",
      progress: 40,
      verdict: null,
      risk_score: null,
      error: "The audit stopped responding and was stopped. Run it again.",
    }),
  ]);
  let rerunCalls = 0;
  await page.route(`**/api/runs/${RUN_ID}/rerun`, (route) => {
    if (route.request().method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: corsHeaders(route.request()) });
    }
    rerunCalls += 1;
    if (rerunCalls === 1) {
      return jsonResponse(
        route,
        {
          error: {
            code: "bad_request",
            message:
              "The uploaded code for this run is no longer stored. Start a new audit and upload the zip again.",
          },
        },
        400,
      );
    }
    return jsonResponse(route, run({ id: NEW_RUN_ID, status: "queued", progress: 0 }), 201);
  });
  await page.route(`**/api/runs/${NEW_RUN_ID}`, (route) =>
    jsonResponse(route, run({ id: NEW_RUN_ID, status: "queued", progress: 0, verdict: null })),
  );

  await page.goto(`/audits/${RUN_ID}`);
  const alert = page.getByRole("alert").filter({ hasText: "This audit failed" });
  await expect(
    alert.getByText("The audit stopped responding and was stopped. Run it again."),
  ).toBeVisible();
  await expect(alert).toContainText("It stopped at Check the live site.");
  await expect(alert.getByRole("link", { name: "Start a new audit" })).toBeVisible();
  await expect(page).toHaveTitle("pocket-notes audit: failed | LaunchAudit");

  // The first try fails because the zip is gone; the message says so.
  await alert.getByRole("button", { name: "Run again" }).click();
  await expect(alert).toContainText(
    "Could not run it again: The uploaded code for this run is no longer stored.",
  );

  // The second try starts a new run and opens it.
  await alert.getByRole("button", { name: "Run again" }).click();
  await expect(page).toHaveURL(`/audits/${NEW_RUN_ID}`, { timeout: 15_000 });
  await expect(page.getByText("Queued", { exact: true })).toBeVisible();
});

test("live checks skipped for an unverified domain say so, while running and after", async ({
  page,
}) => {
  await mockRunSequence(page, [
    runningRun({ progress: 80, domain_verified: false }),
    runningRun({ progress: 80, domain_verified: false }),
    run({
      status: "succeeded",
      domain_verified: false,
      live_checked: false,
      live_skipped_reason: "domain_not_verified",
      journey_ran: false,
      journey_skipped_reason: "domain_not_verified",
    }),
  ]);

  await page.goto(`/audits/${RUN_ID}`);
  const live = stageRow(page, "Check the live site");
  await expect(live).toContainText("Skipped");
  await expect(live).toContainText("Live site not checked: domain not verified.");
  await expect(live).not.toContainText("Done");
  await expect(stageRow(page, "Walk the login journey")).toContainText(
    "Login journey not run: domain not verified.",
  );

  const done = page.getByRole("region", { name: "Audit complete" });
  await expect(done).toBeVisible({ timeout: 15_000 });
  await page.keyboard.press("Shift");
  await expect(done.getByText("Not checked in this audit")).toBeVisible();
  await expect(done.getByText("Live site not checked: domain not verified.")).toBeVisible();
  await expect(live).toContainText("Skipped");
  await expect(live).not.toContainText("Done");
});

test("a running audit with no heartbeat says it seems stuck", async ({ page }) => {
  const quiet = new Date(Date.now() - 5 * 60 * 1000).toISOString();
  await mockRunSequence(page, [
    runningRun({ progress: 40, started_at: quiet, heartbeat_at: quiet }),
  ]);

  await page.goto(`/audits/${RUN_ID}`);
  const notice = page.getByRole("region", { name: "This audit seems stuck" });
  await expect(notice).toBeVisible();
  await expect(notice.getByRole("button", { name: "Run again" })).toBeVisible();
  await expect(page.getByText("Not responding")).toBeVisible();
});

test("an unknown or someone else's run shows a not-found page and title", async ({ page }) => {
  await page.route(`**/api/runs/${RUN_ID}`, (route) =>
    jsonResponse(route, { error: { code: "not_found", message: "Audit run not found." } }, 404),
  );

  await page.goto(`/audits/${RUN_ID}`);
  await expect(page.getByRole("heading", { level: 1, name: "Audit not found" })).toBeVisible();
  await expect(page.getByText("There is no audit at this link")).toBeVisible();
  await expect(page).toHaveTitle("Audit not found | LaunchAudit");
});

test.describe("at 390px wide", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("running, stuck, failed and finished views do not scroll sideways", async ({ page }) => {
    const quiet = new Date(Date.now() - 5 * 60 * 1000).toISOString();
    const views = [
      runningRun({ progress: 80, domain_verified: false }),
      runningRun({ progress: 40, started_at: quiet, heartbeat_at: quiet }),
      run({
        status: "failed",
        progress: 15,
        verdict: null,
        risk_score: null,
        error:
          "This repo is too large to scan (more than 2,000 files or 50 MB). Upload a zip of just your app.",
      }),
      run({
        status: "succeeded",
        live_checked: false,
        live_skipped_reason: "live_checks_failed",
        journey_ran: false,
        journey_skipped_reason: "no_test_login",
      }),
    ];
    let current: unknown = views[0];
    await page.route(`**/api/runs/${RUN_ID}`, (route) => jsonResponse(route, current));

    for (const view of views) {
      current = view;
      await page.goto(`/audits/${RUN_ID}`);
      await expect(page.getByRole("heading", { level: 1, name: "pocket-notes" })).toBeVisible();
      await page.keyboard.press("Shift");
      await expectNoHorizontalOverflow(page);
    }
  });
});
