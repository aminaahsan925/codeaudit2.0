import { expect, test, type Page, type Request, type Route } from "@playwright/test";

import { reportPayload, runPayload, RUN_ID, SHARE_TOKEN } from "./fixtures";

// New routes compile on first hit in dev; allow extra time for that.
test.setTimeout(60_000);

/** A 1x1 transparent PNG, served for screenshots that still exist. */
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  "base64",
);

function corsHeaders(request: Request): Record<string, string> {
  return {
    "access-control-allow-origin": request.headers()["origin"] ?? "http://localhost:3000",
    "access-control-allow-credentials": "true",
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

/**
 * The shared report as the API returns it: no share token in the run, the
 * live site skipped because the domain is not verified, a finding with a
 * screenshot and journey steps with screenshots (one of them deleted).
 */
function sharedReport() {
  const base = reportPayload();
  const [secretFinding, cspFinding] = base.findings as Record<string, unknown>[];
  return reportPayload({
    run: runPayload({
      share_token: null,
      is_guest: false,
      domain_verified: false,
      code_checked: true,
      live_checked: false,
      journey_ran: false,
      live_skipped_reason: "domain_not_verified",
      journey_skipped_reason: "domain_not_verified",
      heartbeat_at: null,
    }),
    findings: [
      secretFinding,
      {
        ...cspFinding,
        evidence: {
          screenshot_url: `/api/runs/${RUN_ID}/artifacts/home.png`,
          notes: "Path: /",
        },
      },
    ],
    journey_steps: [
      { name: "Sign up", status: "passed", screenshot_url: "step-01-signup.png", error: null },
      { name: "Log in", status: "passed", screenshot_url: "step-02-login.png", error: null },
    ],
    coverage_notes: [
      "Live site not checked: domain not verified",
      "User journey not run: domain not verified",
    ],
    verdict_reason:
      "Fix first: the live site was not checked (domain not verified), so this report cannot say the deployed app is safe to launch.",
    excluded_from_score: 2,
  });
}

/** Mocks the shared report and the artifacts; returns the artifact URLs requested. */
async function mockSharedReport(page: Page): Promise<URL[]> {
  const artifactRequests: URL[] = [];
  await page.route("**/api/health", (route) =>
    jsonResponse(route, { status: "ok", version: "0.1.0" }),
  );
  await page.route(`**/api/reports/shared/${SHARE_TOKEN}`, (route) =>
    jsonResponse(route, sharedReport()),
  );
  await page.route(`**/api/runs/${RUN_ID}/artifacts/**`, (route) => {
    const url = new URL(route.request().url());
    artifactRequests.push(url);
    if (url.searchParams.get("token") !== SHARE_TOKEN) {
      return jsonResponse(route, { error: { code: "not_found", message: "Artifact not found." } }, 404);
    }
    if (url.pathname.endsWith("/step-02-login.png")) {
      return jsonResponse(
        route,
        {
          error: {
            code: "artifact_missing",
            message: "This screenshot is no longer available.",
          },
        },
        404,
      );
    }
    return route.fulfill({ status: 200, contentType: "image/png", body: PNG });
  });
  return artifactRequests;
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
});

test.describe("shared report", () => {
  test("shows the report with honest coverage", async ({ page }) => {
    await mockSharedReport(page);
    await page.goto(`/r/${SHARE_TOKEN}`);

    await expect(page.getByRole("heading", { level: 1, name: "pocket-notes" })).toBeVisible();
    await expect(page.getByText("Shared report, read only")).toBeVisible();
    await expect(page.getByText("Fix first", { exact: true })).toBeVisible();

    const coverage = page.getByRole("list", { name: "What this audit checked" });
    await expect(coverage.getByRole("listitem")).toHaveText([
      "Code checked",
      "Live site not checked",
      "Login journey not run",
    ]);

    const banner = page.getByRole("region", {
      name: "Live site not checked: domain not verified",
    });
    await expect(banner).toBeVisible();
    await expect(banner).toContainText("The verdict and score cover the code only.");
    // The owner's next step is not shown to someone reading a shared link.
    await expect(banner).not.toContainText("rerun");
    await expect(page.getByText("Live site not checked: domain not verified")).toHaveCount(1);
    await expect(page.getByText("User journey not run: domain not verified")).toBeVisible();

    await expect(page.getByTestId("verdict-note")).toContainText(
      "the live site was not checked (domain not verified)",
    );
    await expect(page.getByTestId("excluded-note")).toHaveText(
      "2 findings in tests, fixtures or examples are shown but do not count toward the score.",
    );
    await expect(page.getByRole("button", { name: "Rerun audit" })).toHaveCount(0);
  });

  test("links the PDF with the share token, in the same tab", async ({ page }) => {
    await mockSharedReport(page);
    await page.goto(`/r/${SHARE_TOKEN}`);

    const pdf = page.getByRole("link", { name: "Download PDF" });
    await expect(pdf).toHaveAttribute(
      "href",
      `/api/runs/${RUN_ID}/report.pdf?token=${SHARE_TOKEN}`,
    );
    await expect(pdf).toHaveAttribute("download", "");
    await expect(pdf).not.toHaveAttribute("target");
  });

  test("loads screenshots with the share token and replaces a missing one", async ({ page }) => {
    const artifactRequests = await mockSharedReport(page);
    await page.goto(`/r/${SHARE_TOKEN}`);

    // Finding evidence screenshot.
    await page.getByRole("button", { name: "Show proof" }).nth(1).click();
    const evidenceShot = page.getByAltText("Screenshot captured during the audit");
    await expect(evidenceShot).toHaveAttribute(
      "src",
      `/api/runs/${RUN_ID}/artifacts/home.png?token=${SHARE_TOKEN}`,
    );
    await expect
      .poll(() => evidenceShot.evaluate((img: HTMLImageElement) => img.naturalWidth))
      .toBeGreaterThan(0);

    // Journey screenshots: one loads, the deleted one shows a placeholder.
    const signup = page.getByAltText("Screenshot of the Sign up step");
    await signup.scrollIntoViewIfNeeded();
    await expect(signup).toHaveAttribute(
      "src",
      `/api/runs/${RUN_ID}/artifacts/step-01-signup.png?token=${SHARE_TOKEN}`,
    );
    await expect(
      page.getByRole("img", { name: "This screenshot is no longer available." }),
    ).toBeVisible();
    await expect(page.getByAltText("Screenshot of the Log in step")).toHaveCount(0);

    expect(artifactRequests.length).toBeGreaterThan(0);
    for (const url of artifactRequests) {
      expect(url.searchParams.get("token")).toBe(SHARE_TOKEN);
    }
  });

  test("fits a 390px wide screen without sideways scrolling", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockSharedReport(page);
    await page.goto(`/r/${SHARE_TOKEN}`);

    await expect(
      page.getByRole("region", { name: "Live site not checked: domain not verified" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Show proof" }).nth(1).click();
    await expect(page.getByRole("tabpanel")).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
