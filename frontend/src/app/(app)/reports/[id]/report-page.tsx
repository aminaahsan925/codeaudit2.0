"use client";

import { ReportPageContent } from "@/components/report-page-content";
import { useReport } from "@/hooks/use-report";

/** The owner's Launch Report for a run, from GET /api/runs/{id}/report. */
export function ReportPage({ runId }: { runId: string }) {
  const query = useReport(runId);
  return <ReportPageContent query={query} />;
}
