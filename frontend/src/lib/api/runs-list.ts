import { apiClient, apiRequest, type RequestOptions } from "./client";
import { ApiError } from "./errors";
import type { AuditRun } from "./runs";

/**
 * GET /api/runs: the signed-in user's audit runs, newest first. Answers 401
 * when nobody is signed in, so only call it for a signed-in user.
 */
export async function listRuns(options?: RequestOptions): Promise<AuditRun[]> {
  const runs = await apiRequest(
    ({ signal }) => apiClient.GET("/api/runs", { signal }),
    options,
  );
  if (!Array.isArray(runs)) {
    throw new ApiError("invalid_response", "The API returned an unexpected run list.", {
      status: 200,
    });
  }
  return runs;
}
