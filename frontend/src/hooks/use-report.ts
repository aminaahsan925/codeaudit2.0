"use client";

import { useQuery } from "@tanstack/react-query";

import {
  getReport,
  getSharedReport,
  type ApiError,
  type Report,
} from "@/lib/api";

export const reportQueryKey = (runId: string) => ["reports", "run", runId] as const;
export const sharedReportQueryKey = (token: string) =>
  ["reports", "shared", token] as const;

/**
 * The full report for a run (/reports/[id]), from the owner route
 * GET /api/runs/{id}/report. The session cookie identifies the owner; a
 * guest run is readable by its id. The run in the payload keeps its share
 * token, which the Share button needs.
 */
export function useReport(runId: string | null) {
  return useQuery<Report, ApiError>({
    queryKey: reportQueryKey(runId ?? ""),
    queryFn: ({ signal }) => getReport(runId as string, { signal }),
    enabled: runId !== null,
  });
}

/** The full report behind a public share token (/r/[token]). */
export function useSharedReport(token: string | null) {
  return useQuery<Report, ApiError>({
    queryKey: sharedReportQueryKey(token ?? ""),
    queryFn: ({ signal }) => getSharedReport(token as string, { signal }),
    enabled: token !== null,
  });
}
