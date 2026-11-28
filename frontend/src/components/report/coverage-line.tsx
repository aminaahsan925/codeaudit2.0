import { CircleCheck, CircleMinus } from "lucide-react";

import { coverageItems, type Coverage } from "@/lib/report";
import { cn } from "@/lib/utils";

/**
 * What this audit actually checked: code, live site, login journey. Each
 * part says "checked" or "not checked" in words and carries a tick or a
 * dash, so the outcome never rests on colour. Driven only by the run's
 * coverage booleans, so it can never claim a check that did not run.
 */
export function CoverageLine({
  coverage,
  className,
}: {
  coverage: Coverage;
  className?: string;
}) {
  return (
    <ul
      aria-label="What this audit checked"
      data-testid="coverage-line"
      className={cn("flex flex-wrap items-center gap-2", className)}
    >
      {coverageItems(coverage).map(({ key, done, label }) => {
        const Mark = done ? CircleCheck : CircleMinus;
        return (
          <li
            key={key}
            data-coverage={key}
            data-done={done}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-xs font-medium",
              done
                ? "border-verdict-launch/25 bg-verdict-launch-tint text-verdict-launch-fg"
                : "border-border bg-sunken text-muted-foreground",
            )}
          >
            <Mark aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={2.25} />
            {label}
          </li>
        );
      })}
    </ul>
  );
}
