import { screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { LazyMotion, MotionGlobalConfig, domAnimation } from "motion/react";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { AuditForm } from "@/components/audit-form";

import { makeRun, RUN_ID } from "./fixtures";
import { renderWithQueryClient } from "./test-utils";

const push = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
}));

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

function renderForm() {
  return renderWithQueryClient(
    <LazyMotion features={domAnimation}>
      <AuditForm />
    </LazyMotion>,
  );
}

function stepHeading(name: RegExp) {
  return screen.getByRole("heading", { level: 2, name });
}

// Multi-step form flows: allow for slow, busy CI machines.
vi.setConfig({ testTimeout: 15_000 });

/** Puts a whole value into a field in one go (a paste), like most people do with URLs. */
async function fill(user: UserEvent, input: HTMLElement, value: string) {
  await user.click(input);
  await user.paste(value);
}

const REPO_URL = "https://github.com/example/pocket-notes";
const LIVE_URL = "https://app.example.com";
const FILE_URL = "https://app.example.com/.well-known/launchaudit-verification.txt";
const TOKEN = "fake-domain-token-for-tests";
const TICKET = {
  host: "app.example.com",
  token: TOKEN,
  file_url: FILE_URL,
  expires_at: "2026-12-06T10:00:00Z",
  verified: false,
};

/** Answers the domain and runs endpoints like the backend does. */
function stubApi({ checkVerified = false }: { checkVerified?: boolean } = {}) {
  return stubFetch(async (req) => {
    const path = new URL(req.url).pathname;
    if (path === "/api/domains/verification") return json(TICKET);
    if (path === "/api/domains/verification/check") {
      return json({
        host: TICKET.host,
        file_url: FILE_URL,
        verified: checkVerified,
        verified_at: checkVerified ? "2026-11-29T10:00:00Z" : null,
      });
    }
    if (path === "/api/runs") return json(makeRun({ status: "queued" }), 201);
    return json({ error: { code: "not_found", message: "Not found." } }, 404);
  });
}

/** Fills the Code step with a repo and opens the Live site step. */
async function reachLiveSite(user: UserEvent) {
  await user.type(screen.getByLabelText("Project name"), "pocket-notes");
  await fill(user, screen.getByLabelText("GitHub repo URL"), REPO_URL);
  await user.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() => expect(stepHeading(/Your live site/)).toBeVisible());
}

/** Fills the Code step with a repo and skips the optional steps. */
async function reachReviewWithRepo(user: UserEvent) {
  await user.type(screen.getByLabelText("Project name"), "pocket-notes");
  await fill(user, screen.getByLabelText("GitHub repo URL"), REPO_URL);
  await user.click(screen.getByRole("button", { name: "Next" }));
  await user.click(screen.getByRole("button", { name: "Skip this step" }));
  await user.click(screen.getByRole("button", { name: "Skip this step" }));
  await waitFor(() => expect(stepHeading(/Review and run/)).toBeVisible());
}

beforeAll(() => {
  // Step changes animate; finish them instantly so content is visible at once.
  MotionGlobalConfig.skipAnimations = true;
});

afterAll(() => {
  MotionGlobalConfig.skipAnimations = false;
});

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockClear();
  window.localStorage.clear();
});

describe("AuditForm", () => {
  it("starts on the Code step with the stepper and the no-account note later", () => {
    renderForm();
    const steps = screen.getByRole("list", { name: "Audit steps" });
    const items = within(steps).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "1CodeCurrent step",
      "2Live siteOptional",
      "3Test loginOptional",
      "4ReviewLast step",
    ]);
    expect(within(steps).getByText("Code").closest("[aria-current]")).toHaveAttribute(
      "aria-current",
      "step",
    );
    expect(stepHeading(/Your code/)).toBeVisible();
    expect(screen.getByLabelText("Project name")).toBeVisible();
    expect(screen.getByLabelText("GitHub repo URL")).toBeVisible();
    expect(screen.getByRole("radio", { name: "GitHub URL" })).toBeChecked();
    expect(screen.queryByLabelText(/Zip upload/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Skip this step" })).not.toBeInTheDocument();
  });

  it("shows one code input at a time", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.click(screen.getByRole("radio", { name: "Zip file" }));

    expect(screen.getByLabelText(/Zip upload/)).toBeVisible();
    expect(screen.queryByLabelText("GitHub repo URL")).not.toBeInTheDocument();
  });

  it("shows validation errors on Next and does not advance or submit an empty form", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch(async () => json(makeRun(), 201));
    renderForm();

    await user.click(screen.getByRole("button", { name: "Next" }));

    expect(screen.getByText("Enter a project name.")).toBeVisible();
    expect(
      screen.getByText("Add a GitHub repo URL or upload a zip file."),
    ).toBeVisible();
    expect(stepHeading(/Your code/)).toBeVisible();
    expect(screen.getByLabelText("Project name")).toHaveFocus();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("validates a field when it loses focus, not while typing, and links the error", async () => {
    const user = userEvent.setup();
    renderForm();
    const repo = screen.getByLabelText("GitHub repo URL");

    await user.type(repo, "http://gitlab.com/x");
    expect(screen.queryByText(/Enter an https GitHub URL/)).not.toBeInTheDocument();
    expect(repo).toHaveAttribute("aria-invalid", "false");

    await user.tab();

    const error = screen.getByText(/Enter an https GitHub URL/);
    expect(error).toBeVisible();
    expect(repo).toHaveAttribute("aria-invalid", "true");
    expect(repo.getAttribute("aria-describedby")).toContain(error.id);

    // Fixing the value clears the error while typing.
    await user.clear(repo);
    await user.type(repo, "https://github.com/example/pocket-notes");
    expect(screen.queryByText(/Enter an https GitHub URL/)).not.toBeInTheDocument();
  });

  it("moves through the steps and focuses each step heading", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText("Project name"), "pocket-notes");
    await user.type(
      screen.getByLabelText("GitHub repo URL"),
      "https://github.com/example/pocket-notes",
    );
    await user.click(screen.getByRole("button", { name: "Next" }));

    await waitFor(() => expect(stepHeading(/Your live site/)).toHaveFocus());
    // The step fades in, so wait until it is fully shown.
    await waitFor(() => expect(screen.getByLabelText("Live site URL")).toBeVisible());
    // The token comes from the server; there is nothing to type or invent.
    expect(screen.queryByLabelText(/verification token/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Create one/ })).not.toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "What is Domain verification?" }),
      ).toBeVisible(),
    );
    const steps = screen.getByRole("list", { name: "Audit steps" });
    await waitFor(() =>
      expect(within(steps).getByRole("button", { name: /Code\s*Done/ })).toBeVisible(),
    );

    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() => expect(stepHeading(/Your code/)).toHaveFocus());
    expect(screen.getByLabelText("Project name")).toHaveValue("pocket-notes");
  });

  it("asks for a token only once a valid live URL is entered", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch(async () => json(makeRun(), 201));
    renderForm();
    await reachLiveSite(user);

    expect(screen.getByText("Enter your live site address above to get your token.")).toBeVisible();
    expect(screen.getByText(/the verdict cannot be Launch/)).toBeVisible();
    await user.type(screen.getByLabelText("Live site URL"), "not a url");
    await user.tab();

    expect(screen.getByText("Enter a valid http(s) URL for the live app.")).toBeVisible();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows a loading state while the token is on its way", async () => {
    const user = userEvent.setup();
    stubFetch(() => new Promise<Response>(() => {}));
    renderForm();
    await reachLiveSite(user);

    await fill(user, screen.getByLabelText("Live site URL"), LIVE_URL);
    await user.tab();

    expect(await screen.findByText("Getting your verification token…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Check now" })).not.toBeInTheDocument();
  });

  it("shows the server-issued token and the exact file address, with copy buttons", async () => {
    const user = userEvent.setup();
    const fetchMock = stubApi();
    renderForm();
    await reachLiveSite(user);

    await fill(user, screen.getByLabelText("Live site URL"), LIVE_URL);
    await user.tab();

    expect(await screen.findByText(TOKEN)).toBeVisible();
    expect(screen.getByText(FILE_URL)).toBeVisible();
    expect(screen.getByRole("button", { name: /Copy address/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Copy token/ })).toBeEnabled();
    expect(screen.getByText(/Not checked yet/)).toBeVisible();
    expect(screen.getByText(/stays the same until/)).toBeVisible();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const req = fetchMock.mock.calls[0]![0];
    expect(new URL(req.url).pathname).toBe("/api/domains/verification");
    expect(await req.json()).toEqual({ url: LIVE_URL });
  });

  it("does not ask again when only the path changes", async () => {
    const user = userEvent.setup();
    const fetchMock = stubApi();
    renderForm();
    await reachLiveSite(user);

    const input = screen.getByLabelText("Live site URL");
    await user.type(input, LIVE_URL);
    await user.tab();
    expect(await screen.findByText(TOKEN)).toBeVisible();
    await user.type(input, "/dashboard");
    await user.tab();

    expect(screen.getByText(TOKEN)).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("checks the file now and shows verified, then carries it to Review", async () => {
    const user = userEvent.setup();
    const fetchMock = stubApi({ checkVerified: true });
    renderForm();
    await reachLiveSite(user);

    await fill(user, screen.getByLabelText("Live site URL"), LIVE_URL);
    await user.tab();
    await user.click(await screen.findByRole("button", { name: "Check now" }));

    expect(await screen.findByText("Verified.")).toBeVisible();
    const check = fetchMock.mock.calls.find(
      ([req]) => new URL(req.url).pathname === "/api/domains/verification/check",
    );
    expect(await check![0].json()).toEqual({ url: LIVE_URL });

    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Skip this step" }));
    await waitFor(() => expect(stepHeading(/Review and run/)).toBeVisible());
    expect(screen.getByText("Verified")).toBeVisible();
  });

  it("says plainly when the file is not found yet", async () => {
    const user = userEvent.setup();
    stubApi({ checkVerified: false });
    renderForm();
    await reachLiveSite(user);

    await fill(user, screen.getByLabelText("Live site URL"), LIVE_URL);
    await user.tab();
    await user.click(await screen.findByRole("button", { name: "Check now" }));

    expect(await screen.findByText("Not verified yet.")).toBeVisible();
    expect(screen.getByText(/does not redirect/)).toBeVisible();
  });

  it("shows the error when no token can be issued, and tries again", async () => {
    const user = userEvent.setup();
    let fail = true;
    const fetchMock = stubFetch(async () =>
      fail
        ? json(
            { error: { code: "bad_request", message: "Enter a valid http(s) live URL." } },
            400,
          )
        : json(TICKET),
    );
    renderForm();
    await reachLiveSite(user);

    await fill(user, screen.getByLabelText("Live site URL"), LIVE_URL);
    await user.tab();

    expect(
      await screen.findByText(
        "We could not get a verification token: Enter a valid http(s) live URL.",
      ),
    ).toBeVisible();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(TOKEN)).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("submits an unverified live site without a domain token", async () => {
    const user = userEvent.setup();
    const fetchMock = stubApi();
    renderForm();
    await reachLiveSite(user);

    await fill(user, screen.getByLabelText("Live site URL"), LIVE_URL);
    await user.tab();
    expect(await screen.findByText(TOKEN)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Skip this step" }));
    await waitFor(() => expect(stepHeading(/Review and run/)).toBeVisible());
    expect(
      screen.getByText("Not verified yet. Live checks run only if the file is in place."),
    ).toBeVisible();
    expect(screen.getByText(/the verdict cannot be Launch/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Run audit" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith(`/audits/${RUN_ID}`));
    const runCall = fetchMock.mock.calls.find(
      ([req]) => new URL(req.url).pathname === "/api/runs",
    );
    const body = await runCall![0].text();
    expect(body).toContain('name="live_url"');
    expect(body).toContain(LIVE_URL);
    expect(body).not.toContain("domain_token");
    expect(body).not.toContain(TOKEN);
  });

  it("summarises the run on Review", async () => {
    const user = userEvent.setup();
    renderForm();

    await reachReviewWithRepo(user);

    expect(screen.getByText("https://github.com/example/pocket-notes")).toBeVisible();
    expect(screen.getByText("Skipped. Only the code is checked.")).toBeVisible();
    expect(screen.getByText(/No account needed/)).toBeVisible();
    const steps = screen.getByRole("list", { name: "Audit steps" });
    expect(within(steps).getByRole("button", { name: /Live site\s*Skipped/ })).toBeVisible();
  });

  it("submits a repo run and navigates to the run page", async () => {
    const user = userEvent.setup();
    stubFetch(async () => json(makeRun({ status: "queued" }), 201));
    renderForm();

    await reachReviewWithRepo(user);
    await user.click(screen.getByRole("button", { name: "Run audit" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith(`/audits/${RUN_ID}`));
  });

  it("submits a zip run with journey credentials", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch(async () => json(makeRun({ status: "queued" }), 201));
    renderForm();

    await user.type(screen.getByLabelText("Project name"), "pocket-notes");
    await user.click(screen.getByRole("radio", { name: "Zip file" }));
    const zip = new File(["fake"], "app.zip", { type: "application/zip" });
    await user.upload(screen.getByLabelText(/Zip upload/), zip);
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Skip this step" }));
    await user.type(screen.getByLabelText("Test account email"), "tester@example.com");
    await user.type(screen.getByLabelText("Test account password"), "hunter2");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Run audit" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith(`/audits/${RUN_ID}`));
    const body = await fetchMock.mock.calls[0]![0].text();
    expect(body).toContain('name="zip_file"');
    expect(body).toContain("tester@example.com");
  });

  it("asks for both test login fields before moving on", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText("Project name"), "pocket-notes");
    await user.type(
      screen.getByLabelText("GitHub repo URL"),
      "https://github.com/example/pocket-notes",
    );
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Skip this step" }));
    await user.type(screen.getByLabelText("Test account email"), "tester@example.com");
    await user.click(screen.getByRole("button", { name: "Next" }));

    expect(
      screen.getByText("Provide both a journey email and password, or neither."),
    ).toBeVisible();
    expect(stepHeading(/Test login/)).toBeVisible();
  });

  it("shows the API error when the audit cannot start", async () => {
    const user = userEvent.setup();
    stubFetch(async () =>
      json(
        { error: { code: "bad_request", message: "Too many audits this hour." } },
        429,
      ),
    );
    renderForm();

    await reachReviewWithRepo(user);
    await user.click(screen.getByRole("button", { name: "Run audit" }));

    await waitFor(() =>
      expect(
        screen.getByText(/The audit could not start: Too many audits this hour\./),
      ).toBeVisible(),
    );
    expect(push).not.toHaveBeenCalled();
  });

  it("disables the submit button while the run is starting", async () => {
    const user = userEvent.setup();
    let release: (value: Response) => void = () => {};
    stubFetch(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    renderForm();

    await reachReviewWithRepo(user);
    await user.click(screen.getByRole("button", { name: "Run audit" }));

    expect(
      screen.getByRole("button", { name: "Starting audit…" }),
    ).toBeDisabled();
    release(json(makeRun({ status: "queued" }), 201));
    await waitFor(() => expect(push).toHaveBeenCalled());
  });
});
