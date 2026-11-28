import {
  CircleCheck,
  CircleMinus,
  Clock,
  Hourglass,
  LoaderCircle,
  OctagonX,
  type LucideIcon,
} from "lucide-react";

import { cn } from "@/lib/utils";
import { RUN_STATUS_LABEL, type AuditRunStatus } from "@/lib/report";

const config: Record<
  AuditRunStatus,
  { icon: LucideIcon; tone: string; spin?: boolean }
> = {
  queued: {
    icon: Clock,
    tone: "bg-muted text-muted-foreground border-border",
  },
  running: {
    icon: LoaderCircle,
    tone: "bg-brand-soft text-brand-fg border-brand/30",
    spin: true,
  },
  succeeded: {
    icon: CircleCheck,
    tone: "bg-verdict-launch-tint text-verdict-launch-fg border-verdict-launch/45",
  },
  failed: {
    icon: OctagonX,
    tone: "bg-sev-critical-tint text-sev-critical-fg border-sev-critical/40",
  },
  cancelled: {
    icon: CircleMinus,
    tone: "bg-muted text-muted-foreground border-border",
  },
};

/** A run that says it is going but has gone quiet. */
const stalledConfig: { icon: LucideIcon; tone: string; spin?: boolean; label: string } = {
  icon: Hourglass,
  tone: "bg-verdict-fix-tint text-verdict-fix-fg border-verdict-fix/45",
  label: "Not responding",
};

/**
 * The run status as a word plus an icon, so it never relies on colour.
 * `stalled` marks a queued or running run that seems stuck.
 */
export function RunStatusBadge({
  status,
  stalled = false,
  className,
}: {
  status: AuditRunStatus;
  stalled?: boolean;
  className?: string;
}) {
  const showStalled = stalled && (status === "running" || status === "queued");
  const { icon: Icon, tone, spin } = showStalled ? stalledConfig : config[status];
  return (
    <span
      data-status={showStalled ? "stalled" : status}
      className={cn(
        "inline-flex h-6 items-center gap-1.5 rounded-sm border px-2 text-xs font-semibold whitespace-nowrap",
        tone,
        className,
      )}
    >
      <Icon
        aria-hidden="true"
        className={cn("size-3.5 shrink-0", spin && "motion-safe:animate-spin")}
      />
      {showStalled ? stalledConfig.label : RUN_STATUS_LABEL[status]}
    </span>
  );
}
