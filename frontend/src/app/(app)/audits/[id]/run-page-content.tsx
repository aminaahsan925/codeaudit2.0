"use client";

import { Clock, FileSearch, TriangleAlert } from "lucide-react";
import * as m from "motion/react-m";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { ButtonLink } from "@/components/button-link";
import { EmptyState } from "@/components/empty-state";
import { ErrorState } from "@/components/error-state";
import { PageHeader } from "@/components/page-header";
import { RunProgress } from "@/components/run-progress";
import { RunStatusBadge } from "@/components/run-status-badge";
import { popIn } from "@/components/ui/motion";
import { ScoreRing } from "@/components/ui/score-ring";
import { Skeleton } from "@/components/ui/skeleton";
import { VerdictBadge } from "@/components/verdict-badge";
import { useRun } from "@/hooks/use-run";
import type { AuditRun, AuditRunStatus } from "@/lib/api";
import { formatDateTime } from "@/lib/dates";
import { VERDICT_PLAIN } from "@/lib/glossary";
import { isActiveRunStatus } from "@/lib/report";
import { cn } from "@/lib/utils";

import { RunAgainButton, RunAgainMessage, useRunAgain } from "./run-again";
import { RunPipeline } from "./run-pipeline";
import {
  SLOW_RUN_MS,
  findStage,
  formatDuration,
  getStages,
  msBetween,
  skippedStages,
  stuckReason,
  type StageView,
  type StuckReason,
} from "./run-stages";

/** How long the finished verdict shows before the report opens on its own. */
export const AUTO_OPEN_DELAY_MS = 1_500;

/** Events that count as the person using the page, which stops the auto-open. */
const INTERACTION_EVENTS = ["pointerdown", "keydown", "focusin"] as const;

const TITLE_SUFFIX = " | LaunchAudit";

// Next's route announcer reads the title aloud after a navigation, so these
// avoid repeating the status badge word for word.
const STATUS_TITLE: Record<AuditRunStatus, string> = {
  queued: "not started yet",
  running: "in progress",
  succeeded: "finished",
  failed: "failed",
  cancelled: "cancelled",
};

/**
 * Sets the tab title from what the page shows. The route's static metadata
 * cannot know the run, so a missing run would otherwise keep "Audit run".
 */
function useDocumentTitle(title: string | null) {
  useEffect(() => {
    if (title) document.title = `${title}${TITLE_SUFFIX}`;
  }, [title]);
}

/** The current time, ticking every second while `live` is true. */
function useNow(live: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const id = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(id);
  }, [live]);
  return now;
}

/**
 * Opens `href` after AUTO_OPEN_DELAY_MS unless the person clicks, presses a
 * key or moves focus first. It replaces the history entry, so Back skips
 * this page instead of landing on it and being sent forward again. With
 * reduced motion on, nothing animates but the report still opens.
 */
function useAutoOpen(href: string, enabled: boolean): boolean {
  const router = useRouter();
  const [stopped, setStopped] = useState(false);

  useEffect(() => {
    if (!enabled) return;
    const stop = () => {
      cleanup();
      setStopped(true);
    };
    const timer = window.setTimeout(() => {
      cleanup();
      router.replace(href);
    }, AUTO_OPEN_DELAY_MS);
    function cleanup() {
      window.clearTimeout(timer);
      for (const name of INTERACTION_EVENTS) document.removeEventListener(name, stop, true);
    }
    for (const name of INTERACTION_EVENTS) document.addEventListener(name, stop, true);
    return cleanup;
  }, [enabled, href, router]);

  return enabled && !stopped;
}

function PageFrame({ children }: { children: ReactNode }) {
  return <div className="container-page flex flex-col gap-8 py-10 sm:py-14">{children}</div>;
}

/** Status, start time and duration under the page title. */
function RunMeta({ run, now, stalled }: { run: AuditRun; now: number; stalled: boolean }) {
  const started = formatDateTime(run.started_at);
  let duration: string | null = null;
  if (run.status === "running") {
    const ms = msBetween(run.started_at, now);
    duration = ms === null ? null : `Running for ${formatDuration(ms)}`;
  } else if (run.status === "succeeded" || run.status === "failed") {
    const ms = msBetween(run.started_at, run.finished_at);
    if (ms !== null) duration = `${run.status === "succeeded" ? "Took" : "Stopped after"} ${formatDuration(ms)}`;
  }

  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted-foreground">
      <RunStatusBadge status={run.status} stalled={stalled} />
      {run.status === "queued" ? <span>Waiting to start</span> : null}
      {started && run.started_at ? (
        <span>
          Started <time dateTime={run.started_at}>{started}</time>
        </span>
      ) : null}
      {duration ? <span className="tabular-nums">{duration}</span> : null}
    </div>
  );
}

function PipelineCard({
  stages,
  aside,
  className,
}: {
  stages: StageView[];
  aside?: ReactNode;
  className?: string;
}) {
  return (
    <section
      aria-labelledby="run-stages-title"
      className={cn(
        "grid min-w-0 overflow-hidden rounded-2xl border bg-card shadow-card",
        aside ? "lg:grid-cols-[minmax(0,1fr)_19rem]" : "",
        className,
      )}
    >
      <div className="flex min-w-0 flex-col gap-5 px-5 py-6 sm:px-8 sm:py-7">
        <h2 id="run-stages-title" className="text-lg">
          What the audit does
        </h2>
        <RunPipeline stages={stages} />
      </div>
      {aside ? (
        <div className="order-first flex min-w-0 flex-col gap-6 border-b bg-sunken/60 px-5 py-6 sm:px-8 lg:order-none lg:border-b-0 lg:border-l lg:px-6 lg:py-7">
          {aside}
        </div>
      ) : null}
    </section>
  );
}

/** The stages this run skipped and why, with what to do about each. */
function SkippedList({ stages, className }: { stages: StageView[]; className?: string }) {
  const skipped = skippedStages(stages);
  if (skipped.length === 0) return null;
  // Both live stages skip for the same reason; say what to do once, after the last.
  const hints = new Map<string, string>();
  for (const stage of skipped) if (stage.hint) hints.set(stage.hint, stage.id);
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      <h3 className="text-base">Not checked in this audit</h3>
      <ul className="flex flex-col gap-2 text-sm">
        {skipped.map((stage) => (
          <li key={stage.id} className="flex flex-col gap-0.5">
            <span className="text-foreground">{stage.note}</span>
            {stage.hint && hints.get(stage.hint) === stage.id ? (
              <span className="text-muted-foreground">{stage.hint}</span>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Shown while a running audit has gone quiet; polling carries on underneath. */
function StuckNotice({ run, reason, now }: { run: AuditRun; reason: StuckReason; now: number }) {
  const again = useRunAgain(run.id);
  const quiet = msBetween(run.heartbeat_at ?? run.started_at, now);

  return (
    <section
      aria-labelledby="run-stuck-title"
      className="flex flex-col gap-4 rounded-2xl border border-verdict-fix/45 bg-verdict-fix-tint px-5 py-5 shadow-card sm:flex-row sm:px-6"
    >
      <TriangleAlert aria-hidden="true" className="size-5 shrink-0 text-verdict-fix-fg sm:mt-0.5" />
      <div className="flex min-w-0 flex-col gap-2">
        <h2 id="run-stuck-title" className="text-base">
          This audit seems stuck
        </h2>
        <p className="max-w-prose text-sm text-foreground">
          {reason === "unreachable"
            ? "This page cannot reach LaunchAudit right now, so the progress shown may be out of date. It keeps trying on its own."
            : `The audit has not reported back${quiet === null ? "" : ` for ${formatDuration(quiet)}`}. The server stops audits that stop responding, and this page will show it when that happens.`}
        </p>
        <p className="max-w-prose text-sm text-foreground">
          You can keep waiting, or run the audit again now.
        </p>
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <RunAgainButton starting={again.starting} onStart={() => void again.start()} />
        </div>
        <RunAgainMessage error={again.error} announce />
      </div>
    </section>
  );
}

function SlowNotice({ running }: { running: StageView | undefined }) {
  return (
    <section
      aria-labelledby="run-slow-title"
      className="flex items-start gap-3 rounded-2xl border border-input bg-card px-5 py-4 shadow-card"
    >
      <Clock aria-hidden="true" className="mt-0.5 size-5 shrink-0 text-brand" />
      <div className="flex flex-col gap-1">
        <h2 id="run-slow-title" className="text-base">
          Taking longer than usual
        </h2>
        <p className="max-w-prose text-sm text-muted-foreground">
          {running ? (
            <>
              Still running: <span className="font-medium text-foreground">{running.label}</span>.{" "}
            </>
          ) : null}
          Large repos and slow live sites take longer.
        </p>
      </div>
    </section>
  );
}

function ActiveRun({
  run,
  stages,
  now,
  stuck,
}: {
  run: AuditRun;
  stages: StageView[];
  now: number;
  stuck: StuckReason | null;
}) {
  const running = findStage(stages, "running");
  const elapsed = run.status === "running" ? msBetween(run.started_at, now) : null;
  const slow = elapsed !== null && elapsed >= SLOW_RUN_MS;

  return (
    <>
      {stuck ? <StuckNotice run={run} reason={stuck} now={now} /> : null}
      {!stuck && slow ? <SlowNotice running={running} /> : null}

      <PipelineCard
        stages={stages}
        aside={
          <>
            <RunProgress progress={run.progress} />
            <p className="text-sm text-muted-foreground">
              {running ? (
                <>
                  Now: <span className="font-medium text-foreground">{running.label}</span>
                </>
              ) : (
                "Waiting for the audit to start."
              )}
            </p>
            <p className="text-sm text-muted-foreground">
              Keep this link. The report opens here when the audit finishes, even if you close the
              page.
            </p>
          </>
        }
      />

      <p aria-live="polite" aria-atomic="true" className="sr-only">
        {stuck ? "This audit seems stuck. " : ""}
        {running ? `${running.label}. ` : ""}
        {Math.round(run.progress)} percent complete.
      </p>
    </>
  );
}

function FinishedRun({ run, stages }: { run: AuditRun; stages: StageView[] }) {
  const href = `/reports/${run.id}`;
  const opening = useAutoOpen(href, true);

  return (
    <>
      <section
        aria-labelledby="run-done-title"
        className="flex flex-col gap-8 rounded-2xl border bg-card px-5 py-7 shadow-card sm:flex-row sm:items-center sm:px-8"
      >
        {run.risk_score !== null ? (
          <ScoreRing score={run.risk_score} verdict={run.verdict} size={132} className="shrink-0" />
        ) : null}
        <div className="flex min-w-0 flex-col items-start gap-4">
          <h2 id="run-done-title" className="text-xl">
            Audit complete
          </h2>
          {run.verdict ? (
            <m.div variants={popIn} initial="hidden" animate="show" className="flex flex-col gap-2">
              <VerdictBadge verdict={run.verdict} size="lg" />
              <p className="max-w-prose text-muted-foreground">{VERDICT_PLAIN[run.verdict]}</p>
            </m.div>
          ) : (
            <p className="max-w-prose text-muted-foreground">The report is ready.</p>
          )}
          <SkippedList stages={stages} className="w-full max-w-prose border-t pt-4" />
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-1">
            <ButtonLink href={href} size="lg">
              Open the report
            </ButtonLink>
            <p aria-live="polite" className="text-sm text-muted-foreground">
              {opening ? "Opening the report. Click or press any key to stay here." : ""}
            </p>
          </div>
        </div>
      </section>
      <PipelineCard stages={stages} />
    </>
  );
}

function FailedRun({ run, stages }: { run: AuditRun; stages: StageView[] }) {
  const failed = findStage(stages, "failed");
  const again = useRunAgain(run.id);
  const error = run.error ?? "The audit stopped before it finished, so there is no report.";
  // Server messages for stopped runs already say what to do.
  const hint = /run it again/i.test(error)
    ? null
    : (failed?.failureHint ?? "Check the repo URL or zip, then run the audit again.");

  return (
    <>
      <ErrorState
        title="This audit failed"
        actions={
          <>
            <RunAgainButton starting={again.starting} onStart={() => void again.start()} />
            <ButtonLink href="/audits/new" variant="outline">
              Start a new audit
            </ButtonLink>
            {again.error ? (
              <div className="basis-full pt-1">
                {/* The panel is already an alert, so this is announced without its own role. */}
                <RunAgainMessage error={again.error} />
              </div>
            ) : null}
          </>
        }
      >
        <p className="text-base font-medium break-words text-foreground">{error}</p>
        {failed ? (
          <p className="mt-2">
            It stopped at <span className="font-medium text-foreground">{failed.label}</span>.
          </p>
        ) : null}
        {hint ? <p className="mt-1">{hint}</p> : null}
      </ErrorState>
      <PipelineCard stages={stages} />
    </>
  );
}

function RunView({
  run,
  dataUpdatedAt,
  errorUpdatedAt,
}: {
  run: AuditRun;
  dataUpdatedAt: number;
  errorUpdatedAt: number;
}) {
  const stages = getStages(run);
  const active = isActiveRunStatus(run.status);
  const now = useNow(active);
  const stuck = stuckReason({ run, now, dataUpdatedAt, errorUpdatedAt });

  useDocumentTitle(`${run.project_name} audit: ${STATUS_TITLE[run.status]}`);

  return (
    <PageFrame>
      <div className="flex min-w-0 flex-col gap-4">
        <PageHeader title={run.project_name}>
          {active ? "This page updates on its own while the audit runs. There is no need to refresh it." : null}
        </PageHeader>
        <RunMeta run={run} now={now} stalled={stuck !== null} />
      </div>

      {active ? <ActiveRun run={run} stages={stages} now={now} stuck={stuck} /> : null}
      {run.status === "succeeded" ? <FinishedRun run={run} stages={stages} /> : null}
      {run.status === "failed" ? <FailedRun run={run} stages={stages} /> : null}
      {run.status === "cancelled" ? (
        <EmptyState
          icon={TriangleAlert}
          title="This audit was cancelled"
          actions={<ButtonLink href="/audits/new">Run a new audit</ButtonLink>}
        >
          <p>The audit stopped before it finished, so there is no report.</p>
        </EmptyState>
      ) : null}
    </PageFrame>
  );
}

/** A run that does not exist, or belongs to someone else (the API answers 404 for both). */
function RunNotFound() {
  useDocumentTitle("Audit not found");
  return (
    <PageFrame>
      <PageHeader title="Audit not found" />
      <EmptyState
        icon={FileSearch}
        title="There is no audit at this link"
        actions={
          <>
            <ButtonLink href="/audits/new">Run an audit</ButtonLink>
            <ButtonLink href="/reports" variant="outline">
              See your audits
            </ButtonLink>
          </>
        }
      >
        <p>
          The link may be old or mistyped, or the audit belongs to another account. If you started
          it, sign in with the account you used.
        </p>
      </EmptyState>
    </PageFrame>
  );
}

/** Same footprint as the running view, so the page does not jump when data lands. */
function RunSkeleton() {
  return (
    <PageFrame>
      <div aria-busy="true" aria-label="Loading the audit run" className="flex flex-col gap-8">
        <div className="flex flex-col gap-4">
          <Skeleton className="h-10 w-72 max-w-full sm:h-11" />
          <Skeleton className="h-6 w-56 max-w-full" />
        </div>
        <div className="grid overflow-hidden rounded-2xl border bg-card shadow-card lg:grid-cols-[minmax(0,1fr)_19rem]">
          <div className="flex flex-col gap-6 px-5 py-6 sm:px-8 sm:py-7">
            <Skeleton className="h-6 w-48 max-w-full" />
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i} className="flex gap-4">
                <Skeleton className="size-7 shrink-0 rounded-full" />
                <div className="flex flex-1 flex-col gap-2">
                  <Skeleton className="h-5 w-40 max-w-full" />
                  <Skeleton className="h-4 w-full max-w-sm" />
                </div>
              </div>
            ))}
          </div>
          <div className="order-first flex flex-col gap-4 border-b bg-sunken/60 px-5 py-6 sm:px-8 lg:order-none lg:border-b-0 lg:border-l lg:px-6 lg:py-7">
            <Skeleton className="h-10 w-32" />
            <Skeleton className="h-2 w-full" />
          </div>
        </div>
      </div>
    </PageFrame>
  );
}

function RunLoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  useDocumentTitle("Audit could not load");
  return (
    <PageFrame>
      <PageHeader title="Audit run" />
      <ErrorState title="The run could not be loaded" onRetry={onRetry}>
        <p>{message}</p>
      </ErrorState>
    </PageFrame>
  );
}

/**
 * The run page: a live pipeline while the run is queued or running (the
 * hook polls every 2 seconds), the verdict when it succeeds, followed by
 * the report, and the server's error with Run again when it fails. A poll
 * that fails after the run has loaded keeps the run on screen; if polls
 * keep failing, or the run stops sending heartbeats, it says the audit
 * seems stuck while polling carries on.
 */
export function RunPageContent({ runId }: { runId: string }) {
  const runQuery = useRun(runId);
  const run = runQuery.data;

  if (runQuery.isPending) return <RunSkeleton />;

  if (runQuery.isError && runQuery.error.code === "not_found") return <RunNotFound />;

  if (run) {
    return (
      <RunView
        run={run}
        dataUpdatedAt={runQuery.dataUpdatedAt}
        errorUpdatedAt={runQuery.isError ? runQuery.errorUpdatedAt : 0}
      />
    );
  }

  if (runQuery.isError) {
    return (
      <RunLoadError message={runQuery.error.message} onRetry={() => void runQuery.refetch()} />
    );
  }

  return <RunNotFound />;
}
