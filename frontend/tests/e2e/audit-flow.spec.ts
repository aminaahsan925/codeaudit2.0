import { expect, test, type Page, type Request, type Route } from "@playwright/test";

import { NEW_RUN_ID, reportPayload, runPayload, RUN_ID, SHARE_TOKEN } from "./fixtures";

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

/** Fills the Code step with a repo, skips Live site and Test login, then runs. */
async function runRepoAudit(page: Page) {
  await page.goto("/audits/new");
  await page.getByLabel("Project name").fill("pocket-notes");
  await page
    .getByLabel("GitHub repo URL")
    .fill("https://github.com/example/pocket-notes");
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page.getByRole("heading", { level: 2, name: /Your live site/ })).toBeFocused();
  await page.getByRole("button", { name: "Skip this step" }).click();
  await expect(page.getByRole("heading", { level: 2, name: /Test login/ })).toBeFocused();
  await page.getByRole("button", { name: "Skip this step" }).click();
  await expect(page.getByRole("heading", { level: 2, name: /Review and run/ })).toBeVisible();
  await page.getByRole("button", { name: "Run audit" }).click();
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await mockHealthOk(page);
});

test.describe("new audit form", () => {
  test("shows validation errors without submitting", async ({ page }) => {
    await page.goto("/audits/new");

    await page.getByRole("button", { name: "Next", exact: true }).click();

    await expect(page.getByText("Enter a project name.")).toBeVisible();
    await expect(
      page.getByText("Add a GitHub repo URL or upload a zip file.").first(),
    ).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: /Your code/ })).toBeVisible();
    await expect(page).toHaveURL(/\/audits\/new$/);
  });

  test("submits and navigates to the run page, then to the report", async ({ page }) => {
    let runCalls = 0;
    await page.route("**/api/runs", (route) => {
      if (route.request().method() === "POST") {
        return jsonResponse(route, runPayload({ status: "queued", progress: 0 }), 201);
      }
      return route.abort("blockedbyclient");
    });
    await page.route(`**/api/runs/${RUN_ID}`, (route) => {
      runCalls += 1;
      // The first polls see the run in progress; later polls see it done.
      if (runCalls <= 2) {
        return jsonResponse(route, runPayload({ status: "running", progress: 40 }));
      }
      return jsonResponse(route, runPayload({ status: "succeeded", progress: 100 }));
    });
    // The report page reads the owner route; the shared route stays mocked
    // for the share link.
    await page.route(`**/api/runs/${RUN_ID}/report`, (route) =>
      jsonResponse(route, reportPayload()),
    );
    await page.route(`**/api/reports/shared/${SHARE_TOKEN}`, (route) =>
      jsonResponse(route, reportPayload()),
    );

    await runRepoAudit(page);

    await expect(page).toHaveURL(`/audits/${RUN_ID}`, { timeout: 15_000 });
    await expect(
      page.getByRole("heading", { level: 1, name: "pocket-notes" }),
    ).toBeVisible();
    await expect(page.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "40");

    await expect(page.getByText("Audit complete")).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole("link", { name: "Open the report" })).toBeVisible();

    // The finished run opens its report by itself after a short pause.
    await expect(page).toHaveURL(`/reports/${RUN_ID}`, { timeout: 15_000 });
    await expect(page.getByText("Fix first", { exact: true }).first()).toBeVisible();
    await expect(
      page.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();
  });

  test("shows the API error when the audit cannot start", async ({ page }) => {
    await page.route("**/api/runs", (route) => {
      if (route.request().method() === "POST") {
        return jsonResponse(
          route,
          { error: { code: "bad_request", message: "Too many audits this hour." } },
          429,
        );
      }
      return route.abort("blockedbyclient");
    });

    await runRepoAudit(page);

    await expect(
      page.getByText("The audit could not start: Too many audits this hour."),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/audits\/new$/);
  });
});

const LIVE_URL = "https://pocket-notes.example.app";
const FILE_URL = "https://pocket-notes.example.app/.well-known/launchaudit-verification.txt";
const DOMAIN_TOKEN = "fake-domain-token-for-e2e";

/** Mocks the server-issued domain verification endpoints. */
async function mockDomainVerification(page: Page, { verified }: { verified: boolean }) {
  const requested: string[] = [];
  await page.route("**/api/domains/verification", (route) => {
    requested.push(route.request().postData() ?? "");
    return jsonResponse(route, {
      host: "pocket-notes.example.app",
      token: DOMAIN_TOKEN,
      file_url: FILE_URL,
      expires_at: "2026-12-06T10:00:00Z",
      verified: false,
    });
  });
  await page.route("**/api/domains/verification/check", (route) =>
    jsonResponse(route, {
      host: "pocket-notes.example.app",
      file_url: FILE_URL,
      verified,
      verified_at: verified ? "2026-11-29T10:00:00Z" : null,
    }),
  );
  return requested;
}

test.describe("live site verification", () => {
  test("shows the server-issued token, then runs without sending a domain token", async ({
    page,
  }) => {
    const requested = await mockDomainVerification(page, { verified: true });
    let runBody = "";
    await page.route("**/api/runs", (route) => {
      if (route.request().method() === "POST") {
        runBody = route.request().postDataBuffer()?.toString("utf8") ?? "";
        return jsonResponse(route, runPayload({ status: "queued", progress: 0 }), 201);
      }
      return route.abort("blockedbyclient");
    });
    await page.route(`**/api/runs/${RUN_ID}`, (route) =>
      jsonResponse(route, runPayload({ status: "queued", progress: 0 })),
    );

    await page.goto("/audits/new");
    await page.getByLabel("Project name").fill("pocket-notes");
    await page
      .getByLabel("GitHub repo URL")
      .fill("https://github.com/example/pocket-notes");
    await page.getByRole("button", { name: "Next", exact: true }).click();
    await expect(page.getByRole("heading", { level: 2, name: /Your live site/ })).toBeFocused();

    await page.getByLabel("Live site URL").fill(LIVE_URL);
    await page.getByLabel("Live site URL").blur();

    await expect(page.getByText(DOMAIN_TOKEN, { exact: true })).toBeVisible();
    await expect(page.getByText(FILE_URL, { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: /Copy token/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /Copy address/ })).toBeVisible();
    expect(JSON.parse(requested[0]!)).toEqual({ url: LIVE_URL });

    await page.getByRole("button", { name: "Check now" }).click();
    await expect(page.getByText("Verified.", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Next", exact: true }).click();
    await expect(page.getByRole("heading", { level: 2, name: /Test login/ })).toBeFocused();
    await page.getByRole("button", { name: "Skip this step" }).click();
    await expect(page.getByRole("heading", { level: 2, name: /Review and run/ })).toBeVisible();
    await expect(page.getByText("Verified", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Run audit" }).click();

    await expect(page).toHaveURL(`/audits/${RUN_ID}`, { timeout: 15_000 });
    expect(runBody).toContain('name="live_url"');
    expect(runBody).toContain(LIVE_URL);
    expect(runBody).not.toContain("domain_token");
    expect(runBody).not.toContain(DOMAIN_TOKEN);
  });

  test("does not block running when the site is not verified", async ({ page }) => {
    await mockDomainVerification(page, { verified: false });
    await page.route("**/api/runs", (route) => {
      if (route.request().method() === "POST") {
        return jsonResponse(route, runPayload({ status: "queued", progress: 0 }), 201);
      }
      return route.abort("blockedbyclient");
    });
    await page.route(`**/api/runs/${RUN_ID}`, (route) =>
      jsonResponse(route, runPayload({ status: "queued", progress: 0 })),
    );

    await page.goto("/audits/new");
    await page.getByLabel("Project name").fill("pocket-notes");
    await page
      .getByLabel("GitHub repo URL")
      .fill("https://github.com/example/pocket-notes");
    await page.getByRole("button", { name: "Next", exact: true }).click();
    await page.getByLabel("Live site URL").fill(LIVE_URL);
    await page.getByLabel("Live site URL").blur();
    await page.getByRole("button", { name: "Check now" }).click();
    await expect(page.getByText("Not verified yet.", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Next", exact: true }).click();
    await page.getByRole("button", { name: "Skip this step" }).click();
    await expect(page.getByText(/the verdict cannot be Launch/)).toBeVisible();
    await page.getByRole("button", { name: "Run audit" }).click();
    await expect(page).toHaveURL(`/audits/${RUN_ID}`, { timeout: 15_000 });
  });

  test("the live site step fits a 390px wide screen", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockDomainVerification(page, { verified: false });

    await page.goto("/audits/new");
    await page.getByLabel("Project name").fill("pocket-notes");
    await page
      .getByLabel("GitHub repo URL")
      .fill("https://github.com/example/pocket-notes");
    await page.getByRole("button", { name: "Next", exact: true }).click();
    await page.getByLabel("Live site URL").fill(LIVE_URL);
    await page.getByLabel("Live site URL").blur();
    await page.getByRole("button", { name: "Check now" }).click();
    await expect(page.getByText("Not verified yet.", { exact: true })).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
});

test.describe("history", () => {
  test("a created run appears on the reports page", async ({ page }) => {
    await page.route("**/api/runs", (route) => {
      if (route.request().method() === "POST") {
        return jsonResponse(route, runPayload({ status: "queued", progress: 0 }), 201);
      }
      return route.abort("blockedbyclient");
    });
    await page.route(`**/api/runs/${RUN_ID}`, (route) =>
      jsonResponse(route, runPayload({ status: "succeeded", progress: 100 })),
    );

    await runRepoAudit(page);
    await expect(page).toHaveURL(`/audits/${RUN_ID}`, { timeout: 15_000 });

    await page.goto("/reports");
    await expect(
      page.getByRole("link", { name: "View the Launch Report for pocket-notes" }),
    ).toBeVisible();
  });
});

test.describe("rerun", () => {
  test("rerunning from the report navigates to the new run", async ({ page }) => {
    await page.route(`**/api/runs/${RUN_ID}`, (route) =>
      jsonResponse(route, runPayload()),
    );
    // The report page reads the owner route; the shared route stays mocked
    // for the share link.
    await page.route(`**/api/runs/${RUN_ID}/report`, (route) =>
      jsonResponse(route, reportPayload()),
    );
    await page.route(`**/api/reports/shared/${SHARE_TOKEN}`, (route) =>
      jsonResponse(route, reportPayload()),
    );
    await page.route(`**/api/runs/${RUN_ID}/rerun`, (route) => {
      // The JSON rerun POST sends a CORS preflight first.
      if (route.request().method() === "OPTIONS") {
        return route.fulfill({
          status: 204,
          headers: corsHeaders(route.request()),
        });
      }
      return jsonResponse(
        route,
        runPayload({ id: NEW_RUN_ID, status: "queued", progress: 0 }),
        201,
      );
    });
    await page.route(`**/api/runs/${NEW_RUN_ID}`, (route) =>
      jsonResponse(route, runPayload({ id: NEW_RUN_ID, status: "queued", progress: 0 })),
    );

    await page.goto(`/reports/${RUN_ID}`);
    await expect(
      page.getByText("Database admin key is shipped to the browser"),
    ).toBeVisible();

    await page.getByRole("button", { name: "Rerun audit" }).click();
    await expect(page).toHaveURL(`/audits/${NEW_RUN_ID}`, { timeout: 15_000 });
    await expect(page.getByText("Queued")).toBeVisible();
  });
});
