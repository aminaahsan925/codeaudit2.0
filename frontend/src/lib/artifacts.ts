/*
  Screenshot URLs for a run's artifacts.

  Every URL is relative (/api/runs/...): Next.js proxies /api/* to the
  backend on this origin, so the browser never needs the backend's address.

  Access follows the run: the owner's session cookie (or a guest run's id)
  is enough on the owner report. The shared report has no session, so its
  artifact URLs carry the share token as ?token=<share token>.
*/

const ARTIFACT_PATH = /^\/api\/runs\/([^/?#]+)\/artifacts\/([^/?#]+)$/;
const PLAIN_FILENAME = /^[^/\\]+$/;

function withToken(path: string, token: string | null | undefined): string {
  return token ? `${path}?token=${encodeURIComponent(token)}` : path;
}

/**
 * Relative URL of a run artifact by its bare filename, e.g.
 * `/api/runs/<id>/artifacts/step-01-signup.png`, with `?token=` when a
 * share token is given.
 */
export function artifactUrl(runId: string, name: string, token?: string | null): string {
  return withToken(
    `/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(name)}`,
    token,
  );
}

function isSafeName(name: string): boolean {
  return PLAIN_FILENAME.test(name) && !name.includes("..");
}

/**
 * Resolves a screenshot reference from the API into a loadable, relative URL.
 *
 * Finding evidence carries an artifact path (`/api/runs/{id}/artifacts/{name}`);
 * journey steps carry a bare filename (`step-01-signup.png`). Both resolve to
 * this run's artifact route, with `?token=` when `token` is given (shared
 * view). An absolute URL is only accepted when it points at this run's
 * artifact route, and is reduced to its relative path. Returns null for an
 * empty, unsafe or foreign value.
 */
export function resolveScreenshotUrl(
  runId: string,
  value: string | null | undefined,
  token?: string | null,
): string | null {
  const trimmed = value?.trim();
  if (!trimmed) return null;
  if (trimmed.includes("\\")) return null;

  let path = trimmed;
  if (/^https?:\/\//i.test(trimmed)) {
    try {
      path = new URL(trimmed).pathname;
    } catch {
      return null;
    }
  }

  if (path.startsWith("/")) {
    const match = ARTIFACT_PATH.exec(path);
    if (!match) return null;
    const [, pathRunId, name] = match;
    let decodedRunId: string;
    let decodedName: string;
    try {
      decodedRunId = decodeURIComponent(pathRunId!);
      decodedName = decodeURIComponent(name!);
    } catch {
      return null;
    }
    if (decodedRunId !== runId || !isSafeName(decodedName)) return null;
    return artifactUrl(runId, decodedName, token);
  }

  if (!isSafeName(trimmed)) return null;
  return artifactUrl(runId, trimmed, token);
}
