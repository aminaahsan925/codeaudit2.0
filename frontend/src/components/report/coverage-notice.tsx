import { Globe, Info, TriangleAlert } from "lucide-react";

import {
  LIVE_SKIPPED_BODY,
  LIVE_SKIPPED_NEXT_STEP,
  LIVE_SKIPPED_TITLE,
  type LiveSkippedReason,
} from "@/lib/report";
import { cn } from "@/lib/utils";

/*
  The server's coverage notes repeat the live-site reason ("Live site not
  checked: domain not verified"). When the banner shows that reason, those
  notes are left out so the page says it once.
*/
const LIVE_NOTE_PREFIX = "live site not checked";

/**
 * Says plainly what the audit did not check. A banner when the live site
 * was skipped (a warning when the user asked for it and it did not happen,
 * neutral for a code-only audit), then the server's coverage notes. The
 * shared view leaves out the owner's next step.
 */
export function CoverageNotice({
  liveSkippedReason,
  notes,
  readOnly = false,
  className,
}: {
  liveSkippedReason: LiveSkippedReason | null;
  notes: string[] | undefined;
  readOnly?: boolean;
  className?: string;
}) {
  // `notes` can be missing in reports from an older backend.
  const allNotes = notes ?? [];
  const otherNotes = liveSkippedReason
    ? allNotes.filter((note) => !note.trim().toLowerCase().startsWith(LIVE_NOTE_PREFIX))
    : allNotes;
  if (!liveSkippedReason && otherNotes.length === 0) return null;

  const warn = liveSkippedReason !== null && liveSkippedReason !== "no_live_url";
  const Icon = warn ? TriangleAlert : Globe;

  return (
    <div className={cn("flex min-w-0 max-w-3xl flex-col gap-2.5", className)}>
      {liveSkippedReason ? (
        <section
          aria-labelledby="live-coverage-heading"
          data-testid="coverage-banner"
          data-reason={liveSkippedReason}
          className={cn(
            "flex gap-3 rounded-2xl border px-4 py-3.5 sm:px-5",
            warn
              ? "border-verdict-fix/30 bg-verdict-fix-tint text-verdict-fix-fg"
              : "bg-card text-foreground shadow-xs",
          )}
        >
          <Icon
            aria-hidden="true"
            className={cn("mt-0.5 size-5 shrink-0", warn ? null : "text-muted-foreground")}
          />
          <div className="flex min-w-0 flex-col gap-1">
            <h2 id="live-coverage-heading" className="text-base text-pretty">
              {LIVE_SKIPPED_TITLE[liveSkippedReason]}
            </h2>
            <p className={cn("max-w-prose text-sm text-pretty", warn ? "text-foreground" : "text-muted-foreground")}>
              {LIVE_SKIPPED_BODY[liveSkippedReason]}
              {readOnly ? null : ` ${LIVE_SKIPPED_NEXT_STEP[liveSkippedReason]}`}
            </p>
          </div>
        </section>
      ) : null}
      {otherNotes.length > 0 ? (
        <ul aria-label="Coverage notes" className="flex flex-col gap-1.5">
          {otherNotes.map((note) => (
            <li key={note} className="flex gap-2 text-sm text-muted-foreground">
              <Info aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
              <span className="min-w-0 text-pretty">{note}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
