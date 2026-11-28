import { CalendarDays, Code2, Eye, Globe } from "lucide-react";

import { CoverageLine } from "@/components/report/coverage-line";
import type { AuditRun } from "@/lib/api";
import { formatDateTime } from "@/lib/dates";
import type { Coverage } from "@/lib/report";

/**
 * Project name, when it ran, which code and which site, then the coverage
 * line: what the audit actually checked. The live URL is labelled "not
 * checked" when the live checks did not run, so naming the site never
 * implies it was tested. The shared view adds a "Shared report, read only"
 * note.
 */
export function ReportHeader({
  run,
  coverage,
  readOnly = false,
}: {
  run: AuditRun;
  coverage: Coverage;
  readOnly?: boolean;
}) {
  const runDate = formatDateTime(run.finished_at ?? run.started_at);
  return (
    <header className="flex min-w-0 flex-col gap-3">
      <h1 className="text-3xl leading-tight text-balance break-words sm:text-[2.5rem] sm:leading-[1.1]">
        {run.project_name}
      </h1>
      <ul className="flex min-w-0 flex-wrap items-center gap-x-5 gap-y-1.5 text-sm text-muted-foreground">
        {readOnly ? (
          <li className="flex items-center gap-1.5 font-medium text-foreground">
            <Eye aria-hidden="true" className="size-4 shrink-0" />
            Shared report, read only
          </li>
        ) : null}
        {runDate ? (
          <li className="flex items-center gap-1.5">
            <CalendarDays aria-hidden="true" className="size-4 shrink-0" />
            <span>
              <span className="sr-only">Audited on </span>
              {runDate}
            </span>
          </li>
        ) : null}
        <li className="flex min-w-0 max-w-full items-center gap-1.5">
          <Code2 aria-hidden="true" className="size-4 shrink-0" />
          {run.repo_url ? (
            <span className="min-w-0 truncate font-mono text-xs">
              <span className="sr-only">Code from </span>
              {run.repo_url.replace(/^https?:\/\//, "")}
            </span>
          ) : (
            <span>Code from an uploaded zip</span>
          )}
        </li>
        <li className="flex min-w-0 max-w-full items-center gap-1.5">
          <Globe aria-hidden="true" className="size-4 shrink-0" />
          {run.live_url ? (
            <>
              <span className="min-w-0 truncate font-mono text-xs">
                <span className="sr-only">Live site </span>
                {run.live_url.replace(/^https?:\/\//, "")}
              </span>
              {coverage.liveChecked ? null : (
                <span className="shrink-0">(not checked)</span>
              )}
            </>
          ) : (
            <span>No live site given</span>
          )}
        </li>
      </ul>
      <CoverageLine coverage={coverage} />
    </header>
  );
}
