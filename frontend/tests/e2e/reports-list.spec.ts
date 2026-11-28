import { expect, test, type Page, type Route } from "@playwright/test";

import { RUN_ID, runPayload } from "./fixtures";

// The reports route compiles on first hit in dev; allow extra time for that.
test.setTimeout(60_000);

const ACCOUNT_RUN_ID = "55555555-5555-4555-8555-555555555555";
const GUEST_RUN_ID = "66666666-6666-4666-8666-666666666666";
const RUNS_STORAGE_KEY = "launchaudit:runs:v1";

const USER = {
  subject: "00000000-0000-0000-0000-000000000001",
  email: "ada@example.com",
  name: "Ada Lovelace",
  picture_url: null,
  demo: false,
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

interface MockOptions {
  signedIn: boolean;
  /** How GET /api/runs answers: the runs, or an HTTP error status. */
  accountRuns?: unknown[] | number;
}

/** Mocks the same-origin API and records the paths the page asked for. */
async function mockApi(page: Page, { signedIn, accountRuns = [] }: MockOptions) {
  const calls: string[] = [];
  await page.route("**/api/**", (route) => {
    const { pathname } = new URL(route.request().url());
    calls.push(pathname);
    if (pathname === "/api/health") return json(route, { status: "ok", version: "0.1.0" });
    if (pathname === "/api/auth/me") {
      return signedIn
        ? json(route, USER)
        : json(route, { error: { code: "unauthorized", message: "Not signed in." } }, 401);
    }
    if (pathname === "/api/runs") {
      if (!signedIn) {
        return json(route, { error: { code: "unauthorized", message: "Not signed in." } }, 401);
      }
      return typeof accountRuns === "number"
        ? json(route, { error: { code: "internal_error", message: "Something went wrong." } }, accountRuns)
        : json(route, accountRuns);
    }
    if (pathname === `/api/runs/${GUEST_RUN_ID}`) {
      return json(
        route,
        runPayload({ id: GUEST_RUN_ID, project_name: "guest-shop", risk_score: 7.8, verdict: "do_not_launch" }),
      );
    }
    if (pathname === `/api/runs/${RUN_ID}`) return json(route, runPayload());
    return json(route, { error: { code: "not_found", message: "Not found." } }, 404);
  });
  return { calls };
}

/** Puts a guest run in this browser's history before the page loads. */
async function storeGuestRun(page: Page) {
  await page.addInitScript(
    ([key, id]) => {
      window.localStorage.setItem(
        key,
        JSON.stringify([{ id, projectName: "guest-shop", createdAt: "2026-11-25T10:00:00.000Z" }]),
      );
    },
    [RUNS_STORAGE_KEY, GUEST_RUN_ID] as const,
  );
}

const ACCOUNT_RUNS = [
  runPayload({
    id: ACCOUNT_RUN_ID,
    project_name: "account-blog",
    status: "running",
    progress: 40,
    verdict: null,
    risk_score: null,
    started_at: "2026-11-26T09:00:00Z",
    finished_at: null,
    is_guest: false,
  }),
  runPayload({ is_guest: false }),
];

function reportLinks(page: Page) {
  return page.getByRole("list", { name: "Reports" }).getByRole("link");
}

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
});

test.describe("reports list", () => {
  test("a signed-in user sees their account runs merged with this browser's runs", async ({
    page,
  }) => {
    await storeGuestRun(page);
    await mockApi(page, { signedIn: true, accountRuns: ACCOUNT_RUNS });
    await page.goto("/reports");

    await expect(reportLinks(page)).toHaveCount(3, { timeout: 15_000 });
    await expect(reportLinks(page)).toHaveText([/account-blog/, /guest-shop/, /pocket-notes/]);
    await expect(reportLinks(page).nth(0)).toHaveAccessibleName("Follow the audit for account-blog");
    await expect(reportLinks(page).nth(0)).toHaveAttribute("href", `/audits/${ACCOUNT_RUN_ID}`);
    await expect(reportLinks(page).nth(2)).toHaveAttribute("href", `/reports/${RUN_ID}`);
    await expect(page.getByText(/saved to your account and any run in this browser/)).toBeVisible();
    await expect(page.getByRole("banner").getByRole("button", { name: "Sign out" })).toBeVisible();
  });

  test("a signed-out user sees only this browser's runs and a sign-in link", async ({ page }) => {
    await storeGuestRun(page);
    const api = await mockApi(page, { signedIn: false });
    await page.goto("/reports");

    await expect(reportLinks(page)).toHaveCount(1, { timeout: 15_000 });
    await expect(reportLinks(page).first()).toHaveAccessibleName(
      "View the Launch Report for guest-shop",
    );
    await expect(page.getByText(/Only audits run in this browser are listed/)).toBeVisible();
    await expect(page.getByRole("banner").getByRole("link", { name: "Sign in" })).toBeVisible();
    expect(api.calls).not.toContain("/api/runs");
  });

  test("keeps this browser's runs and says so when the account list fails", async ({ page }) => {
    await storeGuestRun(page);
    await mockApi(page, { signedIn: true, accountRuns: 500 });
    await page.goto("/reports");

    const notice = page.getByRole("status").filter({ hasText: "could not be loaded" });
    await expect(notice).toBeVisible({ timeout: 15_000 });
    await expect(notice.getByRole("button", { name: "Try again" })).toBeVisible();
    await expect(reportLinks(page)).toHaveCount(1);
    await expect(reportLinks(page).first()).toHaveAccessibleName(
      "View the Launch Report for guest-shop",
    );
  });

  test.describe("at 390px", () => {
    test.use({ viewport: { width: 390, height: 844 } });

    test("shows Sign in in the top bar when signed out, without sideways scrolling", async ({
      page,
    }) => {
      await storeGuestRun(page);
      await mockApi(page, { signedIn: false });
      await page.goto("/reports");

      await expect(reportLinks(page)).toHaveCount(1, { timeout: 15_000 });
      await expect(page.getByRole("banner").getByRole("link", { name: "Sign in" })).toBeVisible();
      await expectNoHorizontalOverflow(page);
    });

    test("lists account runs for a signed-in user without sideways scrolling", async ({ page }) => {
      await storeGuestRun(page);
      await mockApi(page, { signedIn: true, accountRuns: ACCOUNT_RUNS });
      await page.goto("/reports");

      await expect(reportLinks(page)).toHaveCount(3, { timeout: 15_000 });
      await expect(page.getByRole("banner").getByRole("button", { name: "Sign out" })).toBeVisible();
      await expectNoHorizontalOverflow(page);
    });

    test("the failure notice fits without sideways scrolling", async ({ page }) => {
      await storeGuestRun(page);
      await mockApi(page, { signedIn: true, accountRuns: 500 });
      await page.goto("/reports");

      await expect(page.getByRole("status").filter({ hasText: "could not be loaded" })).toBeVisible({
        timeout: 15_000,
      });
      await expectNoHorizontalOverflow(page);
    });
  });
});
