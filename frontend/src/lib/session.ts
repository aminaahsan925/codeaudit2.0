/**
 * Session helpers. The session itself lives in an HttpOnly cookie the
 * browser sends with every same-origin API call, so JavaScript never holds
 * it: no code here reads, stores or sends the session token.
 */

/** Fired in this tab when sign-in or sign-out happens. */
export const SESSION_CHANGED_EVENT = "launchaudit:session-changed";

/** Where a successful sign-in goes when no safe `next` path is given. */
export const DEFAULT_SIGNED_IN_PATH = "/reports";

export function notifySessionChanged(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new Event(SESSION_CHANGED_EVENT));
}

/** Paths a sign-in must never return to: the API and the auth pages themselves. */
const BLOCKED_NEXT_PREFIXES = ["/api/", "/sign-in", "/auth/"];

/**
 * The post-sign-in destination from a `?next=` value, or the default.
 *
 * Only same-origin paths are accepted: the value must start with a single
 * "/" and must still resolve to this origin. That rejects absolute URLs,
 * protocol-relative `//evil.example` and backslash tricks, so the sign-in
 * page cannot be used as an open redirect.
 */
export function safeNextPath(
  raw: string | null | undefined,
  fallback: string = DEFAULT_SIGNED_IN_PATH,
): string {
  if (!raw) return fallback;
  const value = raw.trim();
  if (!value.startsWith("/") || value.startsWith("//") || value.includes("\\")) {
    return fallback;
  }
  // Control characters (tabs, newlines) are stripped by URL parsers and can
  // turn "/\t/evil.example" into "//evil.example".
  if (/[\u0000-\u001f\u007f]/.test(value)) return fallback;

  const base = "https://launchaudit.invalid";
  let url: URL;
  try {
    url = new URL(value, base);
  } catch {
    return fallback;
  }
  if (url.origin !== base) return fallback;

  const path = `${url.pathname}${url.search}${url.hash}`;
  if (
    BLOCKED_NEXT_PREFIXES.some(
      (prefix) => url.pathname === prefix.replace(/\/$/, "") || url.pathname.startsWith(prefix),
    )
  ) {
    return fallback;
  }
  return path;
}
