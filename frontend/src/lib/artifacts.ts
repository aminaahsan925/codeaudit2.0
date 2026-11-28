/**
 * Same-origin URL of a run artifact (screenshot or PDF). Next.js proxies
 * /api/* to the backend. Artifacts are public by run id; the name must be
 * a bare filename.
 */
export function artifactUrl(runId: string, name: string): string {
  return (
    `/api/runs/${encodeURIComponent(runId)}` +
    `/artifacts/${encodeURIComponent(name)}`
  );
}

/**
 * Resolves a screenshot reference from the API into a loadable URL.
 *
 * Finding evidence carries a same-origin path
 * (`/api/runs/{id}/artifacts/{name}.png`), which is used as is; journey
 * steps carry a bare filename (`signup.png`). Absolute URLs pass through
 * unchanged. Returns null for an empty or unsafe value.
 */
export function resolveScreenshotUrl(
  runId: string,
  value: string | null | undefined,
): string | null {
  if (!value) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (trimmed.startsWith("/api/runs/")) {
    return trimmed.includes("..") || trimmed.includes("\\") ? null : trimmed;
  }
  if (trimmed.includes("/") || trimmed.includes("\\") || trimmed.includes("..")) {
    return null;
  }
  return artifactUrl(runId, trimmed);
}
