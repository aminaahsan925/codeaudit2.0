import { z } from "zod";

/*
  The only module that reads process.env (enforced by ESLint).

  The browser talks to the API on this site's own origin (/api/*). Next.js
  proxies those requests to the backend (see the rewrites in next.config.ts),
  so the browser never needs the backend's address and there are no
  NEXT_PUBLIC_* variables. BACKEND_URL is server-only: read it through
  serverEnv(), which only next.config.ts calls.

  Anything prefixed NEXT_PUBLIC_ is shipped to the browser: never put
  secrets there.
*/

const DEV_BACKEND_URL = "http://localhost:8000";

/**
 * Used when a production build has no BACKEND_URL, so a deploy with a
 * missing variable still builds and proxies to the deployed LaunchAudit API
 * (see docs/deploy-vercel.md). A warning naming BACKEND_URL is printed.
 */
export const DEFAULT_PRODUCTION_BACKEND_URL =
  "https://launchaudit-api.whitetree-e69eecc8.centralindia.azurecontainerapps.io";

const nodeEnvSchema = z
  .enum(["development", "test", "production"])
  .default("development");

const backendUrlSchema = z
  .url({
    protocol: /^https?$/,
    error: "must be an absolute http(s) URL, e.g. https://api.example.com",
  })
  .transform((value) => value.replace(/\/+$/, ""))
  .refine(
    (value) => {
      const url = new URL(value);
      return url.pathname === "/" && url.search === "" && url.hash === "";
    },
    {
      error:
        "must be the backend origin only, with no path, e.g. https://api.example.com " +
        "(the proxy adds /api itself)",
    },
  );

function blankToUndefined(value: string | undefined): string | undefined {
  return value === undefined || value.trim() === "" ? undefined : value.trim();
}

export class EnvError extends Error {
  override name = "EnvError";
}

export type NodeEnv = "development" | "test" | "production";

export interface Env {
  NODE_ENV: NodeEnv;
  /**
   * @deprecated Always "" now that the API is same-origin (Next rewrites
   * /api/* to BACKEND_URL). Not read from process.env and no longer used
   * by the app. Use plain "/api/..." paths.
   */
  NEXT_PUBLIC_API_BASE_URL: "";
}

/** Server-only settings. Never import these into client code. */
export interface ServerEnv {
  /** Origin the /api/* proxy forwards to, e.g. https://api.example.com. */
  BACKEND_URL: string;
}

function parseNodeEnv(value: string | undefined): NodeEnv {
  const nodeEnv = nodeEnvSchema.safeParse(blankToUndefined(value));
  if (!nodeEnv.success) {
    throw new EnvError(
      "Invalid environment: NODE_ENV must be development, test or production.",
    );
  }
  return nodeEnv.data;
}

export function parseEnv(raw: Record<string, string | undefined>): Env {
  return {
    NODE_ENV: parseNodeEnv(raw.NODE_ENV),
    NEXT_PUBLIC_API_BASE_URL: "",
  };
}

export function parseServerEnv(raw: Record<string, string | undefined>): ServerEnv {
  const nodeEnv = parseNodeEnv(raw.NODE_ENV);
  // NEXT_PUBLIC_API_BASE_URL is the old name for the same API origin. It is
  // accepted as a fallback so existing deploys keep building until
  // BACKEND_URL is set; the value is only used server-side for the rewrite.
  const rawBackendUrl =
    blankToUndefined(raw.BACKEND_URL) ?? blankToUndefined(raw.NEXT_PUBLIC_API_BASE_URL);
  let fallback = DEV_BACKEND_URL;
  if (rawBackendUrl === undefined && nodeEnv === "production") {
    fallback = DEFAULT_PRODUCTION_BACKEND_URL;
    console.warn(
      "Warning: BACKEND_URL is not set. The /api/* proxy will use the default " +
        `LaunchAudit API at ${DEFAULT_PRODUCTION_BACKEND_URL}. Set BACKEND_URL ` +
        "to the API origin to silence this (see docs/deploy-vercel.md).",
    );
  }

  const backendUrl = backendUrlSchema.safeParse(rawBackendUrl ?? fallback);
  if (!backendUrl.success) {
    const reason = backendUrl.error.issues[0]?.message ?? "is invalid";
    throw new EnvError(`Invalid environment: BACKEND_URL ${reason}.`);
  }

  return { BACKEND_URL: backendUrl.data };
}

export const env: Env = parseEnv({
  NODE_ENV: process.env.NODE_ENV,
});

export const isDevelopment = env.NODE_ENV === "development";
export const isProduction = env.NODE_ENV === "production";

/**
 * Server-only settings, validated on each call. Only next.config.ts calls
 * this. In the browser BACKEND_URL is never defined.
 */
export function serverEnv(): ServerEnv {
  return parseServerEnv({
    NODE_ENV: process.env.NODE_ENV,
    BACKEND_URL: process.env.BACKEND_URL,
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL,
  });
}
