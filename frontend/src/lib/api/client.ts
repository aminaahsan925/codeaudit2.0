import createClient from "openapi-fetch";

import type { paths } from "@/types/api";

import {
  ApiError,
  apiErrorFromResponse,
  apiErrorFromThrown,
} from "./errors";

export const DEFAULT_TIMEOUT_MS = 10_000;

/** Readable cookie the backend sets at sign-in and on GET /api/auth/csrf. */
export const CSRF_COOKIE = "launchaudit_csrf";
/** Header that must echo the CSRF cookie on every state-changing request. */
export const CSRF_HEADER = "X-CSRF-Token";
export const CSRF_PATH = "/api/auth/csrf";

const SAFE_METHODS: ReadonlySet<string> = new Set(["GET", "HEAD", "OPTIONS"]);

/**
 * The API is same-origin: Next.js proxies /api/* to the backend. In the
 * browser this is the page's own origin, so every call is a relative
 * /api/... request. It is spelled out as an absolute origin only because
 * Request objects need one outside a document (tests). On the server it is
 * empty; nothing calls the API during server rendering.
 */
function sameOriginBase(): string {
  return typeof window === "undefined" ? "" : window.location.origin;
}

/** Value of a cookie readable by JavaScript, or null. */
export function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  for (const part of document.cookie.split(";")) {
    const [rawKey, ...rest] = part.split("=");
    if (rawKey?.trim() === name) {
      const value = rest.join("=").trim();
      if (!value) return null;
      try {
        return decodeURIComponent(value);
      } catch {
        return value;
      }
    }
  }
  return null;
}

function attachCsrf(request: Request): Request {
  const token = readCookie(CSRF_COOKIE);
  if (token) request.headers.set(CSRF_HEADER, token);
  return request;
}

async function isCsrfFailure(response: Response): Promise<boolean> {
  if (response.status !== 403) return false;
  try {
    const body: unknown = await response.clone().json();
    return (
      typeof body === "object" &&
      body !== null &&
      (body as { error?: { code?: unknown } }).error?.code === "csrf_failed"
    );
  } catch {
    return false;
  }
}

/**
 * fetch for every API call. Reads (GET/HEAD/OPTIONS) go straight through.
 * Writes carry the CSRF header; if the backend still answers 403
 * csrf_failed (cookie missing or rotated), it re-issues the cookie with
 * GET /api/auth/csrf and retries the write once.
 */
async function apiFetch(request: Request): Promise<Response> {
  // Resolve fetch per call so tests and instrumentation can replace it.
  if (SAFE_METHODS.has(request.method)) return globalThis.fetch(request);

  const retry = request.clone();
  const first = await globalThis.fetch(attachCsrf(request));
  if (!(await isCsrfFailure(first))) return first;

  await globalThis.fetch(
    new Request(`${sameOriginBase()}${CSRF_PATH}`, {
      method: "GET",
      headers: { Accept: "application/json" },
      credentials: "same-origin",
      signal: request.signal,
    }),
  );
  return globalThis.fetch(attachCsrf(retry));
}

/**
 * Low-level typed client. Prefer the per-resource helpers (e.g. getHealth).
 *
 * `credentials: "same-origin"` sends the HttpOnly session cookie, which is
 * first-party because the API sits on this origin. No Authorization header
 * is ever set here: the session lives in the cookie, out of JavaScript's
 * reach.
 */
export const apiClient = createClient<paths>({
  baseUrl: sameOriginBase(),
  headers: { Accept: "application/json" },
  credentials: "same-origin",
  fetch: apiFetch,
});

type FetchResult<TData> = Promise<{
  data?: TData;
  error?: unknown;
  response: Response;
}>;

export interface RequestOptions {
  /** Caller cancellation (e.g. the signal TanStack Query passes to queryFn). */
  signal?: AbortSignal;
  timeoutMs?: number;
}

/**
 * Runs one openapi-fetch call with a timeout and returns its data, or throws
 * an ApiError with `{ code, message }` for any failure.
 */
export async function apiRequest<TData>(
  call: (init: { signal: AbortSignal }) => FetchResult<TData>,
  { signal, timeoutMs = DEFAULT_TIMEOUT_MS }: RequestOptions = {},
): Promise<TData> {
  const timeout = AbortSignal.timeout(timeoutMs);
  const combined = signal ? AbortSignal.any([signal, timeout]) : timeout;

  let result: Awaited<FetchResult<TData>>;
  try {
    result = await call({ signal: combined });
  } catch (error) {
    throw apiErrorFromThrown(error, {
      timedOut: timeout.aborted && !signal?.aborted,
    });
  }

  const { data, error, response } = result;
  if (!response.ok || error !== undefined) {
    throw apiErrorFromResponse(error, response);
  }
  if (data === undefined) {
    throw new ApiError(
      "invalid_response",
      "The API returned an empty response.",
      { status: response.status },
    );
  }
  return data;
}
