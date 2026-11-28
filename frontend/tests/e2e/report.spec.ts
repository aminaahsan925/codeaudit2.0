import { expect, test, type Page, type Request, type Route } from "@playwright/test";

import { reportPayload, runPayload, RUN_ID, SHARE_TOKEN } from "./fixtures";

// New routes compile on first hit in dev; allow extra time for that.
test.setTimeout(60_000);

/**
 * CORS headers that mirror the real API. The app sends the session cookie
 * with every call (credentials: "include"), and browsers reject credentialed
 * responses whose Access-Control-Allow-Origin is "*": the mock must echo the
 * page origin and allow credentials, exactly like the backend does.
 */
function corsHeaders(request: Request): Record<string, string> {
  return {
    "access-control-allow-origin":
      request.headers()["origin"] ?? "http://localhost:3000",
    "access-control-allow-credentials": "true",
    "access-control-allow-methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
    "access-control-allow-headers": "Authorization, Content-Type",
    vary: "Origin",
  };
}

async function mockHealthOk(page: Page) {
  await page.route("**/api/health", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: corsHeaders(route.request()),
      body: JSON.stringify({ status: "ok", version: "0.1.0" }),
    }),
  );
}

function jsonResponse(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers: corsHeaders(route.request()),
    body: JSON.stringify(body),
  });
}

/** Coverage fields of a run whose code, live site and journey all ran. */
const FULL_COVERAGE = {
  code_checked: true,
  live_checked: true,
  journey_ran: true,
  live_skipped_reason: null,
  journey_skipped_reason: null,
  heartbeat_at: null,
};

/** The owner's report: an owned (not guest) run, from GET /api/runs/{id}/report. */
function ownerReport(overrides: Record<string, unknown> = {}) {
  return reportPayload({
    run: runPayload({ ...FULL_COVERAGE, is_guest: false }),
    coverage_notes: [],
    verdict_reason: null,
    excluded_from_score: 0,
    ...overrides,
  });
}

async function mockReport(page: Page, body: unknown = ownerReport()) {
  await page.route(`**/api/runs/${RUN_ID}/report`, (route) => jsonResponse(route, body));
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await mockHealthOk(page);
});

test.describe("report page", () => {
  test("renders verdict, score, counts and findings", async ({ page }) => {
    await mockReport(page);
    await page.goto(`/reports/${RUN_ID}`);

    await expect(
      page.getByRole("heading", { level: 1, name: "pocket-notes" }),
    ).toBeVisible();
    await expect(page.getByText("Fix first", { exact: true })).toBeVisible();
    await expect(page.getByText("Risk score: 4.3 out of 10")).toBeAttached();
    await expect(page.getByText("4.3", { exact: true }).first()).toBeVisible();
    await expect(
      page.getByText("2 problems, most serious first."),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "What is Risk score?" })).toBeVisible();
    await expect(
      page.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
    await expect(
      page.getByText("Pages are served without a Content-Security-Policy"),
    ).toBeVisible();
    await expect(page.getByText("Journey through the live app")).toBeVisible();
  });

  test("expands a finding to show its proof", async ({ page }) => {
    await mockReport(page);
    await page.goto(`/reports/${RUN_ID}`);

    await expect(
      page.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
    await page.getByRole("button", { name: "Show proof" }).first().click();

    await expect(page.getByRole("heading", { name: "Code", exact: true })).toBeVisible();
    await expect(page.getByText(/const adminKey/)).toBeVisible();
    await page.getByRole("tab", { name: "How to fix" }).click();
    await expect(page.getByRole("heading", { name: "Why it matters" })).toBeVisible();
  });

  test("shows the share link and a relative PDF link without a token", async ({ page }) => {
    await mockReport(page);
    await page.goto(`/reports/${RUN_ID}`);

    await page.getByRole("button", { name: "Share" }).click();
    const shareInput = page.getByLabel("Share link");
    await expect(shareInput).toHaveValue(`http://localhost:3000/r/${SHARE_TOKEN}`);
    await page.keyboard.press("Escape");

    // The owner's session cookie authorises the PDF: no token, same tab, a download.
    const pdf = page.getByRole("link", { name: "Download PDF" });
    await expect(pdf).toHaveAttribute("href", `/api/runs/${RUN_ID}/report.pdf`);
    await expect(pdf).toHaveAttribute("download", "");
    await expect(pdf).not.toHaveAttribute("target");
  });

  test("shows what the audit checked", async ({ page }) => {
    await mockReport(page);
    await page.goto(`/reports/${RUN_ID}`);

    const coverage = page.getByRole("list", { name: "What this audit checked" });
    await expect(coverage.getByRole("listitem")).toHaveText([
      "Code checked",
      "Live site checked",
      "Login journey run",
    ]);
    await expect(page.getByTestId("coverage-banner")).toHaveCount(0);
  });

  test("switches proof tabs on the first click", async ({ page }) => {
    await mockReport(page);
    await page.goto(`/reports/${RUN_ID}`);

    // The second finding has evidence and a fix, so it has two tabs.
    await page.getByRole("button", { name: "Show proof" }).nth(1).click();
    const tabs = page.getByRole("tablist", { name: "Proof for this problem" });
    await tabs.getByRole("tab", { name: "How to fix" }).click();
    await expect(tabs.getByRole("tab", { name: "How to fix" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(page.getByRole("tabpanel")).toHaveCount(1);
    await expect(page.getByRole("tabpanel")).toContainText("Serve a Content-Security-Policy header.");
    await tabs.getByRole("tab", { name: "Evidence" }).click();
    await expect(page.getByRole("tabpanel")).toHaveCount(1);
    await expect(page.getByRole("tabpanel")).toContainText("Live request");
  });

  test("shows a not-found state for an unknown run", async ({ page }) => {
    await page.route(`**/api/runs/${RUN_ID}/report`, (route) =>
      jsonResponse(
        route,
        { error: { code: "not_found", message: "Audit run not found." } },
        404,
      ),
    );
    await page.goto(`/reports/${RUN_ID}`);

    await expect(page.getByText("This report was not found")).toBeVisible();
  });
});

test.describe("shared report page", () => {
  test("loads by token without touching the run endpoint", async ({ page }) => {
    let runEndpointCalled = false;
    await page.route(new RegExp(`/api/runs/${RUN_ID}(/report)?$`), (route) => {
      runEndpointCalled = true;
      return route.abort("blockedbyclient");
    });
    await page.route(`**/api/reports/shared/${SHARE_TOKEN}`, (route) =>
      jsonResponse(route, ownerReport({ run: runPayload({ ...FULL_COVERAGE, share_token: null }) })),
    );

    await page.goto(`/r/${SHARE_TOKEN}`);

    await expect(
      page.getByRole("heading", { level: 1, name: "pocket-notes" }),
    ).toBeVisible();
    await expect(page.getByText("Fix first", { exact: true })).toBeVisible();
    await expect(
      page.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
    await expect(page.getByText("Shared report, read only")).toBeVisible();
    await expect(page.getByRole("button", { name: "Rerun audit" })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Run your own audit" })).toBeVisible();
    expect(runEndpointCalled).toBe(false);
  });

  test("shows a not-found state for an unknown token", async ({ page }) => {
    await page.route("**/api/reports/shared/bad-token", (route) =>
      jsonResponse(
        route,
        { error: { code: "not_found", message: "Report not found." } },
        404,
      ),
    );
    await page.goto("/r/bad-token");

    await expect(page.getByText("This report was not found")).toBeVisible();
  });
});
