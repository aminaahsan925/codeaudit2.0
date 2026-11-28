import { expect, test, type Page, type Route } from "@playwright/test";

// New routes compile on first hit in dev; allow extra time for that.
test.setTimeout(60_000);

const DEMO_USER = {
  subject: "demo@launchaudit.local",
  email: "demo@launchaudit.local",
  name: "Demo User",
  picture_url: null,
  demo: true,
};

const DEMO_SESSION = {
  demo: true,
  user: {
    id: "00000000-0000-0000-0000-000000000001",
    email: "demo@launchaudit.local",
    name: "Demo User",
    picture_url: null,
    demo: true,
  },
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

interface MockApi {
  /** Requests seen by the mock, as "METHOD /path". */
  calls: string[];
  /** X-CSRF-Token header sent with the demo-login POST. */
  loginCsrfHeader: () => string | undefined;
}

/**
 * Mocks the same-origin API (/api/* on the app's own origin). With
 * `cookieSticks` false the browser "drops" the session cookie: demo
 * sign-in answers 200 but /api/auth/me stays 401.
 */
async function mockApi(
  page: Page,
  {
    providers = { google: false, demo: true },
    cookieSticks = true,
  }: { providers?: { google: boolean; demo: boolean }; cookieSticks?: boolean } = {},
): Promise<MockApi> {
  let signedIn = false;
  let loginCsrf: string | undefined;
  const calls: string[] = [];

  await page.route("**/api/**", (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    calls.push(`${request.method()} ${pathname}`);

    switch (pathname) {
      case "/api/health":
        return json(route, { status: "ok", version: "0.1.0" });
      case "/api/auth/providers":
        return json(route, providers);
      case "/api/auth/me":
        return signedIn
          ? json(route, DEMO_USER)
          : json(
              route,
              { error: { code: "unauthorized", message: "Authentication is required." } },
              401,
            );
      case "/api/auth/demo-login":
        loginCsrf = request.headers()["x-csrf-token"];
        signedIn = cookieSticks;
        return json(route, DEMO_SESSION);
      case "/api/runs":
        return json(route, []);
      default:
        return json(route, { error: { code: "not_found", message: "Not found." } }, 404);
    }
  });

  return { calls, loginCsrfHeader: () => loginCsrf };
}

/** The sign-in card. Scoped so Next.js's own route announcer (also an alert) never matches. */
const signInCard = (page: Page) =>
  page.getByRole("region", { name: "Sign in to LaunchAudit" });

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
});

test.describe("sign-in", () => {
  test("demo sign-in opens the reports and shows the user", async ({ page, context }) => {
    // The backend's readable CSRF cookie; writes must echo it in a header.
    await context.addCookies([
      { name: "launchaudit_csrf", value: "e2e-csrf", url: "http://localhost:3000" },
    ]);
    const api = await mockApi(page);
    await page.goto("/sign-in");

    await page.getByRole("button", { name: "Demo sign-in" }).click();

    await expect(page).toHaveURL(/\/reports$/);
    const header = page.getByRole("banner");
    await expect(header.getByText("Demo User")).toBeVisible();
    await expect(header.getByText("Demo", { exact: true })).toBeVisible();
    await expect(header.getByRole("button", { name: "Sign out" })).toBeVisible();

    // Same-origin calls, the session confirmed after sign-in, CSRF header sent.
    const loginAt = api.calls.indexOf("POST /api/auth/demo-login");
    expect(loginAt).toBeGreaterThanOrEqual(0);
    expect(api.calls.slice(loginAt + 1)).toContain("GET /api/auth/me");
    expect(api.loginCsrfHeader()).toBe("e2e-csrf");
  });

  test("explains a blocked cookie when the session does not stick", async ({ page }) => {
    await mockApi(page, { cookieSticks: false });
    await page.goto("/sign-in");

    const button = page.getByRole("button", { name: "Demo sign-in" });
    await button.click();

    await expect(signInCard(page).getByRole("alert")).toContainText(
      "Your browser blocked the sign-in cookie. Allow cookies for this site and try again.",
    );
    await expect(page).toHaveURL(/\/sign-in$/);
    await expect(button).toBeEnabled();
  });

  test("shows the message for ?error=state_mismatch", async ({ page }) => {
    await mockApi(page, { providers: { google: true, demo: false } });
    await page.goto("/sign-in?error=state_mismatch");

    await expect(signInCard(page).getByRole("alert")).toContainText("Your sign-in expired");
    await expect(page.getByRole("link", { name: "Continue with Google" })).toHaveAttribute(
      "href",
      "/api/auth/google/login",
    );
  });

  test("shows a designed state when no sign-in option is available", async ({ page }) => {
    await mockApi(page, { providers: { google: false, demo: false } });
    await page.goto("/sign-in");

    await expect(page.getByText("Sign-in isn't available right now.")).toBeVisible();
    await expect(page.getByRole("link", { name: "Run an audit" })).toHaveAttribute(
      "href",
      "/audits/new",
    );
  });

  test("the signed-out top bar links to the sign-in page", async ({ page }) => {
    // Google is off: the top bar must still offer Sign in.
    await mockApi(page, { providers: { google: false, demo: true } });
    await page.goto("/reports");

    const signIn = page.getByRole("banner").getByRole("link", { name: "Sign in" });
    await expect(signIn).toBeVisible();
    await signIn.click();
    await expect(page).toHaveURL(/\/sign-in$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "Sign in to LaunchAudit" }),
    ).toBeVisible();
  });
});
