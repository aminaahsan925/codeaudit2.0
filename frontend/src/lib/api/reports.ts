import type { components } from "@/types/api";

import { apiClient, apiRequest, type RequestOptions } from "./client";

export type Report = components["schemas"]["ReportResponse"];
export type Finding = components["schemas"]["Finding"];
export type JourneyStepView = components["schemas"]["JourneyStepView"];
export type FindingCategory = components["schemas"]["FindingCategory"];
export type FindingEngine = components["schemas"]["FindingEngine"];
export type FindingStatus = components["schemas"]["FindingStatus"];
export type Confidence = components["schemas"]["Confidence"];
export type AIVerdict = components["schemas"]["AIVerdict"];
export type AIVerdictLabel = components["schemas"]["AIVerdictLabel"];
export type TraceStep = components["schemas"]["TraceStep"];
export type Evidence = components["schemas"]["Evidence"];
export type HttpEvidence = components["schemas"]["HttpEvidence"];

/**
 * GET /api/runs/{run_id}/report: the full report for a run. Readable by the
 * run's owner (session cookie) and, for a guest run, by anyone with its id.
 * The run in the response keeps its share token.
 */
export async function getReport(
  runId: string,
  options?: RequestOptions,
): Promise<Report> {
  return apiRequest(
    ({ signal }) =>
      apiClient.GET("/api/runs/{run_id}/report", {
        signal,
        params: { path: { run_id: runId } },
      }),
    options,
  );
}

/**
 * GET /api/reports/shared/{token}: the full report by share token (public).
 * The run in the response has `share_token: null`; the caller already holds
 * the token and passes it on to the PDF and screenshot URLs.
 */
export async function getSharedReport(
  token: string,
  options?: RequestOptions,
): Promise<Report> {
  return apiRequest(
    ({ signal }) =>
      apiClient.GET("/api/reports/shared/{token}", {
        signal,
        params: { path: { token } },
      }),
    options,
  );
}

/** Frontend route for a public shared report. */
export function sharedReportPath(token: string): string {
  return `/r/${encodeURIComponent(token)}`;
}

/**
 * Relative link to the report PDF (`/api/runs/{id}/report.pdf`). Without a
 * token the owner's session cookie authorises the download; the shared view
 * (and a guest run, which has no owner) passes the share token, sent as
 * `?token=<share token>`.
 */
export function reportPdfUrl(runId: string, shareToken?: string | null): string {
  const path = `/api/runs/${encodeURIComponent(runId)}/report.pdf`;
  return shareToken ? `${path}?token=${encodeURIComponent(shareToken)}` : path;
}
