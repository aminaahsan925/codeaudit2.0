import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import AuthCallbackPage from "@/app/auth/callback/page";
import { AuthControls } from "@/components/auth-controls";
import { SignInButton } from "@/components/sign-in-button";
import { SignInOptions } from "@/components/sign-in/sign-in-options";

import { renderWithQueryClient } from "./test-utils";

const nav = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  params: new URLSearchParams(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push: nav.push, replace: nav.replace }),
  useSearchParams: () => nav.params,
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

const pathOf = (req: Request) => new URL(req.url).pathname;

const GOOGLE_USER = {
  subject: "amina@example.com",
  email: "amina@example.com",
  name: "Amina",
  picture_url: "https://example.com/pic.jpg",
  demo: false,
};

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

const COOKIE_MESSAGE =
  "Your browser blocked the sign-in cookie. Allow cookies for this site and try again.";

beforeEach(() => {
  nav.push.mockClear();
  nav.replace.mockClear();
  nav.params = new URLSearchParams();
});

function unauthorized(): Response {
  return json(
    { error: { code: "unauthorized", message: "Authentication is required." } },
    401,
  );
}

/** A guest: /me is 401, providers return the given flags. */
function stubGuest(providers: { google: boolean; demo: boolean }) {
  return stubFetch(async (req) => {
    if (pathOf(req) === "/api/auth/me") return unauthorized();
    return json(providers);
  });
}

/**
 * Demo sign-in backend. `cookieSticks` false models a browser that drops
 * the session cookie: login answers 200 but /me stays 401.
 */
function stubDemoBackend({
  cookieSticks = true,
  login,
}: { cookieSticks?: boolean; login?: () => Promise<Response> } = {}) {
  let signedIn = false;
  return stubFetch(async (req) => {
    const path = pathOf(req);
    if (path === "/api/auth/demo-login") {
      if (login) return login();
      signedIn = cookieSticks;
      return json(DEMO_SESSION);
    }
    if (path === "/api/auth/me") return signedIn ? json(DEMO_USER) : unauthorized();
    return json({ google: false, demo: true });
  });
}

describe("SignInButton", () => {
  it("shows a disabled placeholder while providers load", () => {
    stubFetch(() => new Promise<Response>(() => {}));
    renderWithQueryClient(<SignInButton />);
    expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled();
  });

  it("links Continue with Google to the same-origin login redirect", async () => {
    stubGuest({ google: true, demo: false });
    renderWithQueryClient(<SignInButton />);
    const link = await screen.findByRole("link", { name: "Continue with Google" });
    expect(link).toHaveAttribute("href", "/api/auth/google/login");
    expect(screen.queryByRole("button", { name: "Demo sign-in" })).not.toBeInTheDocument();
  });

  it("shows the clearly-labelled demo sign-in when Google is not configured", async () => {
    stubGuest({ google: false, demo: true });
    renderWithQueryClient(<SignInButton />);
    expect(await screen.findByRole("button", { name: "Demo sign-in" })).toBeEnabled();
    expect(screen.getByText(/creates a new temporary account each time/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Continue with Google" })).not.toBeInTheDocument();
  });

  it("signs in the demo user, confirms with /me, then opens the reports", async () => {
    const fetchMock = stubDemoBackend();
    renderWithQueryClient(<SignInButton />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    await waitFor(() => expect(nav.push).toHaveBeenCalledWith("/reports"));
    const calls = fetchMock.mock.calls.map(([r]) => `${r.method} ${pathOf(r)}`);
    const loginAt = calls.indexOf("POST /api/auth/demo-login");
    expect(loginAt).toBeGreaterThanOrEqual(0);
    expect(calls.slice(loginAt + 1)).toContain("GET /api/auth/me");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("goes to the given next path after demo sign-in", async () => {
    stubDemoBackend();
    renderWithQueryClient(<SignInButton next="/reports/abc" />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    await waitFor(() => expect(nav.push).toHaveBeenCalledWith("/reports/abc"));
  });

  it("disables the button while signing in", async () => {
    stubDemoBackend({ login: () => new Promise<Response>(() => {}) });
    renderWithQueryClient(<SignInButton />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    expect(await screen.findByRole("button", { name: "Signing in..." })).toBeDisabled();
  });

  it("explains a blocked cookie when /me is still 401 after a 200 sign-in", async () => {
    stubDemoBackend({ cookieSticks: false });
    renderWithQueryClient(<SignInButton />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(COOKIE_MESSAGE);
    expect(nav.push).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Demo sign-in" })).toBeEnabled();
  });

  it("explains when demo sign-in has been turned off", async () => {
    stubDemoBackend({
      login: async () =>
        json({ error: { code: "not_found", message: "Not found." } }, 404),
    });
    renderWithQueryClient(<SignInButton />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Demo sign-in is turned off on this server/,
    );
  });

  it("shows a designed state when no sign-in option is available", async () => {
    stubGuest({ google: false, demo: false });
    renderWithQueryClient(<SignInButton />);
    expect(
      await screen.findByText("Sign-in isn't available right now."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("You can still run an audit without an account."),
    ).toBeInTheDocument();
  });

  it("shows an error with a retry when the providers check fails", async () => {
    let calls = 0;
    stubFetch(async (req) => {
      if (pathOf(req) === "/api/auth/me") return unauthorized();
      calls += 1;
      // The hook retries once, so the first two calls fail.
      return calls <= 2
        ? json({ error: { code: "internal_error", message: "Backend is down" } }, 500)
        : json({ google: true, demo: false });
    });
    renderWithQueryClient(<SignInButton />);
    expect(await screen.findByRole("alert", {}, { timeout: 4000 })).toHaveTextContent(
      "Sign-in options did not load",
    );
    expect(calls).toBe(2);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByRole("link", { name: "Continue with Google" }),
    ).toBeInTheDocument();
  });

  it("shows the signed-in user when a session already exists", async () => {
    stubFetch(async (req) => {
      if (pathOf(req) === "/api/auth/me") return json(GOOGLE_USER);
      return json({ google: true, demo: false });
    });
    renderWithQueryClient(<SignInButton />);
    expect(await screen.findByText("Signed in as Amina")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open your reports" })).toHaveAttribute(
      "href",
      "/reports",
    );
  });
});

describe("SignInOptions (sign-in page)", () => {
  it.each([
    ["google_failed", "Google sign-in did not finish"],
    ["state_mismatch", "Your sign-in expired"],
    ["email_unverified", "Your Google email address is not verified"],
    ["something_new", "Sign-in did not finish"],
  ])("shows a message for ?error=%s", async (code, title) => {
    nav.params = new URLSearchParams({ error: code });
    stubGuest({ google: true, demo: false });
    renderWithQueryClient(<SignInOptions />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(title);
    expect(
      await screen.findByRole("link", { name: "Continue with Google" }),
    ).toBeInTheDocument();
  });

  it("shows no error without ?error", async () => {
    stubGuest({ google: true, demo: false });
    renderWithQueryClient(<SignInOptions />);
    await screen.findByRole("link", { name: "Continue with Google" });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Continue without an account" }),
    ).toHaveAttribute("href", "/audits/new");
  });

  it("follows a safe ?next= path after demo sign-in", async () => {
    nav.params = new URLSearchParams({ next: "/audits/new" });
    stubDemoBackend();
    renderWithQueryClient(<SignInOptions />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    await waitFor(() => expect(nav.push).toHaveBeenCalledWith("/audits/new"));
  });

  it("ignores an off-site ?next= and opens the reports", async () => {
    nav.params = new URLSearchParams({ next: "//evil.example/steal" });
    stubDemoBackend();
    renderWithQueryClient(<SignInOptions />);
    fireEvent.click(await screen.findByRole("button", { name: "Demo sign-in" }));
    await waitFor(() => expect(nav.push).toHaveBeenCalledWith("/reports"));
  });

  it("offers running an audit when sign-in is unavailable", async () => {
    stubGuest({ google: false, demo: false });
    renderWithQueryClient(<SignInOptions />);
    expect(
      await screen.findByRole("link", { name: "Run an audit" }),
    ).toHaveAttribute("href", "/audits/new");
  });
});

describe("AuthControls", () => {
  it("shows the signed-in user with picture and a sign-out button", async () => {
    stubFetch(async (req) => {
      if (pathOf(req) === "/api/auth/me") return json(GOOGLE_USER);
      return json({ google: true, demo: false });
    });
    renderWithQueryClient(<AuthControls />);
    expect(await screen.findByText("Amina")).toBeInTheDocument();
    const avatar = screen.getByText("Amina").closest("div")?.querySelector("img");
    expect(avatar).toHaveAttribute("src", "https://example.com/pic.jpg");
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(screen.queryByText("Demo")).not.toBeInTheDocument();
  });

  it("falls back to initials when the picture fails to load", async () => {
    stubFetch(async (req) => {
      if (pathOf(req) === "/api/auth/me") return json(GOOGLE_USER);
      return json({ google: true, demo: false });
    });
    const { container } = renderWithQueryClient(<AuthControls />);
    await screen.findByText("Amina");
    fireEvent.error(container.querySelector("img")!);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("A")).toBeInTheDocument();
  });

  it("labels a demo user as Demo in the header", async () => {
    stubFetch(async (req) => {
      if (pathOf(req) === "/api/auth/me") return json(DEMO_USER);
      return json({ google: false, demo: true });
    });
    renderWithQueryClient(<AuthControls />);
    expect(await screen.findByText("Demo User")).toBeInTheDocument();
    expect(screen.getByText("Demo")).toBeInTheDocument();
  });

  it.each([
    ["Google is available", { google: true, demo: false }],
    ["only demo sign-in is available", { google: false, demo: true }],
    ["no sign-in is available", { google: false, demo: false }],
  ])("links Sign in to /sign-in when signed out and %s", async (_label, providers) => {
    stubGuest(providers);
    renderWithQueryClient(<AuthControls />);
    expect(await screen.findByRole("link", { name: "Sign in" })).toHaveAttribute(
      "href",
      "/sign-in",
    );
  });

  it("still shows Sign in when the API is unreachable", async () => {
    stubFetch(async () => {
      throw new TypeError("Failed to fetch");
    });
    renderWithQueryClient(<AuthControls />);
    expect(await screen.findByRole("link", { name: "Sign in" })).toHaveAttribute(
      "href",
      "/sign-in",
    );
  });

  it("signing out calls logout and goes home", async () => {
    const fetchMock = stubFetch(async (req) => {
      const path = pathOf(req);
      if (path === "/api/auth/me") return json(GOOGLE_USER);
      if (path === "/api/auth/logout") return json({ signed_out: true });
      return json({ google: true, demo: false });
    });
    renderWithQueryClient(<AuthControls />);
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([r]) => pathOf(r) === "/api/auth/logout" && r.method === "POST",
        ),
      ).toBe(true),
    );
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/"));
  });
});

describe("Auth callback page", () => {
  it("opens the reports when the session is there", async () => {
    stubFetch(async () => json(GOOGLE_USER));
    renderWithQueryClient(<AuthCallbackPage />);
    expect(screen.getByRole("status")).toHaveTextContent("Signing you in...");
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/reports"));
  });

  it("returns to sign-in with google_failed when /me is 401", async () => {
    stubFetch(async () => unauthorized());
    renderWithQueryClient(<AuthCallbackPage />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/sign-in?error=google_failed"),
    );
  });
});
