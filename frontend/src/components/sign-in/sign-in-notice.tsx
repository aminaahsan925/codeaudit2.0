import { Info, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * A short message inside the sign-in card. `error` is announced as an
 * alert and carries a warning icon, so colour is never the only signal;
 * `info` is quiet, for states that are not a failure.
 */
export function SignInNotice({
  tone,
  title,
  children,
  className,
}: {
  tone: "error" | "info";
  title: string;
  children?: ReactNode;
  className?: string;
}) {
  const Icon = tone === "error" ? TriangleAlert : Info;
  return (
    <div
      role={tone === "error" ? "alert" : undefined}
      className={cn(
        "flex gap-3 rounded-xl border px-4 py-3 text-sm",
        tone === "error"
          ? "border-sev-critical/30 bg-sev-critical-tint text-sev-critical-fg"
          : "border-border bg-sunken text-foreground",
        className,
      )}
    >
      <Icon
        aria-hidden="true"
        className={cn(
          "mt-0.5 size-4 shrink-0",
          tone === "error" ? "text-sev-critical" : "text-muted-foreground",
        )}
      />
      <div className="flex min-w-0 flex-col gap-0.5">
        <p className="font-semibold">{title}</p>
        {children ? (
          <p className={tone === "error" ? undefined : "text-muted-foreground"}>{children}</p>
        ) : null}
      </div>
    </div>
  );
}
