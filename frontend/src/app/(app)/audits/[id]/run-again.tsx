"use client";

import { RotateCcw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useRerunRun } from "@/hooks/use-run";
import { isApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/** The server's 400 when a zip run's upload has been cleaned up. */
const NOT_STORED = /no longer stored/i;

export interface RunAgainError {
  message: string;
  /** The code is gone, so only a new audit with a fresh upload can help. */
  needsNewUpload: boolean;
}

/**
 * Starts a new run from this one (POST /api/runs/{id}/rerun) and opens it.
 * Journey logins are never stored, so the new run skips the journey unless
 * a new audit is started with a login.
 */
export function useRunAgain(runId: string) {
  const router = useRouter();
  const rerun = useRerunRun();
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<RunAgainError | null>(null);

  async function start() {
    setError(null);
    setStarting(true);
    try {
      // Await rather than use per-call onSuccess, which is dropped if the
      // observer remounts mid-request.
      const next = await rerun.mutateAsync({ runId });
      router.push(`/audits/${next.id}`);
    } catch (caught) {
      const message = isApiError(caught)
        ? caught.message
        : "The audit could not start again. Try again in a minute.";
      setError({ message, needsNewUpload: NOT_STORED.test(message) });
    } finally {
      setStarting(false);
    }
  }

  return { start, starting, error };
}

export function RunAgainButton({
  starting,
  onStart,
  variant = "default",
}: {
  starting: boolean;
  onStart: () => void;
  variant?: "default" | "outline";
}) {
  return (
    <Button type="button" variant={variant} onClick={onStart} disabled={starting}>
      <RotateCcw
        aria-hidden="true"
        className={cn("size-4", starting && "motion-safe:animate-spin [animation-direction:reverse]")}
      />
      {starting ? "Starting…" : "Run again"}
    </Button>
  );
}

/**
 * Why Run again did not start. `announce` makes it an alert of its own;
 * leave it off inside a region that is already an alert.
 */
export function RunAgainMessage({
  error,
  announce = false,
}: {
  error: RunAgainError | null;
  announce?: boolean;
}) {
  if (!error) return null;
  return (
    <div role={announce ? "alert" : undefined} className="flex max-w-prose flex-col gap-1 text-sm">
      <p className="font-medium text-sev-critical-fg">Could not run it again: {error.message}</p>
      {error.needsNewUpload ? (
        <p className="text-muted-foreground">Start a new audit and upload the zip again.</p>
      ) : null}
    </div>
  );
}
