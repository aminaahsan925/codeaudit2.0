import { CircleCheck, CircleDashed, KeyRound, RefreshCw, TriangleAlert } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { InfoTip } from "@/components/ui/info-tip";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useCheckDomainVerification,
  useDomainVerification,
} from "@/hooks/use-domain-verification";
import { usableLiveUrl, verificationHost } from "@/lib/audit-form";
import { formatDateTime } from "@/lib/dates";
import { TERMS } from "@/lib/glossary";
import { cn } from "@/lib/utils";

import { CopySnippet } from "./copy-snippet";
import { describedBy, FieldError, FieldHint, FieldLabel, monoInputClasses } from "./field";
import type { StepFieldProps } from "./steps";

/** One numbered instruction. The steps really are done in this order. */
function Instruction({ number, children }: { number: number; children: ReactNode }) {
  return (
    <li className="flex gap-3">
      <span
        aria-hidden="true"
        className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full border border-border bg-card text-[0.6875rem] font-semibold text-muted-foreground tabular-nums"
      >
        {number}
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-2">{children}</div>
    </li>
  );
}

type VerifyState = "verified" | "missing" | "unchecked";

function VerifyStatus({ state }: { state: VerifyState }) {
  if (state === "verified") {
    return (
      <p className="flex items-start gap-2 rounded-xl border border-verdict-launch/30 bg-verdict-launch-tint px-3 py-2.5 text-sm text-verdict-launch-fg">
        <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        <span>
          <strong className="font-semibold">Verified.</strong> We found your token, so the audit
          checks your live site too.
        </span>
      </p>
    );
  }
  if (state === "missing") {
    return (
      <p className="flex items-start gap-2 rounded-xl border border-verdict-fix/30 bg-verdict-fix-tint px-3 py-2.5 text-sm text-verdict-fix-fg">
        <CircleDashed aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        <span className="min-w-0 break-words">
          <strong className="font-semibold">Not verified yet.</strong> We could not find the token
          in the file. Check that the file holds only the token, opens over https at the exact
          address above, and does not redirect.
        </span>
      </p>
    );
  }
  return (
    <p className="flex items-start gap-2 text-sm text-muted-foreground">
      <CircleDashed aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      <span>
        Not checked yet. You can still run the audit: we look for the file again when it starts.
      </span>
    </p>
  );
}

/**
 * Proving the live site is yours. The backend issues the token for the
 * site's host; the founder serves it at the one file address it gives.
 * Checking now is optional: every run checks the file on its own.
 */
function DomainVerification({ liveUrl, disabled }: { liveUrl: string; disabled: boolean }) {
  const ticket = useDomainVerification(liveUrl);
  const check = useCheckDomainVerification();
  const host = verificationHost(liveUrl);
  const checkIsForHost =
    check.variables !== undefined && verificationHost(check.variables) === host;

  if (ticket.isPending) {
    return (
      <div role="status" className="flex flex-col gap-3">
        <span className="sr-only">Getting your verification token…</span>
        <Skeleton aria-hidden="true" className="h-4 w-48 rounded-[6px] bg-border/70" />
        <Skeleton aria-hidden="true" className="h-9 w-full rounded-[10px] bg-border/70" />
        <Skeleton aria-hidden="true" className="h-9 w-full rounded-[10px] bg-border/70" />
      </div>
    );
  }

  if (ticket.isError) {
    return (
      <div
        role="alert"
        className="flex flex-col items-start gap-3 rounded-xl border border-sev-critical/30 bg-sev-critical-tint px-3 py-3 text-sm text-sev-critical-fg"
      >
        <p className="flex items-start gap-2">
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>We could not get a verification token: {ticket.error.message}</span>
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => void ticket.refetch()}
          disabled={disabled || ticket.isFetching}
        >
          <RefreshCw aria-hidden="true" />
          Try again
        </Button>
      </div>
    );
  }

  const { token, file_url: fileUrl, expires_at: expiresAt } = ticket.data;
  const state: VerifyState = ticket.data.verified
    ? "verified"
    : checkIsForHost && check.isSuccess
      ? "missing"
      : "unchecked";
  const checking = check.isPending && checkIsForHost;
  const expires = formatDateTime(expiresAt);

  return (
    <div className="flex flex-col gap-4">
      <ol className="flex flex-col gap-4" aria-label="How to verify your site">
        <Instruction number={1}>
          <CopySnippet
            id="verify-file"
            label="Create a file at this exact address"
            value={fileUrl}
            copyLabel="Copy address"
            disabled={disabled}
          />
        </Instruction>
        <Instruction number={2}>
          <CopySnippet
            id="verify-token"
            label="Put this token in the file, and nothing else"
            value={token}
            copyLabel="Copy token"
            disabled={disabled}
          />
          {expires ? (
            <p className="text-[0.8125rem] leading-5 text-muted-foreground">
              This token stays the same until {expires}, so you can finish this later.
            </p>
          ) : null}
        </Instruction>
        <Instruction number={3}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => check.mutate(liveUrl)}
              disabled={disabled || checking}
            >
              <RefreshCw aria-hidden="true" className={cn(checking && "animate-spin")} />
              {checking ? "Checking…" : "Check now"}
            </Button>
            <span className="text-[0.8125rem] text-muted-foreground">
              Optional. Each audit checks the file again.
            </span>
          </div>
        </Instruction>
      </ol>

      <div aria-live="polite" className="flex flex-col gap-2">
        {checking ? null : <VerifyStatus state={state} />}
        {check.isError && checkIsForHost ? (
          <p role="alert" className="flex items-start gap-2 text-sm text-sev-critical-fg">
            <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            <span>The check did not finish: {check.error.message}</span>
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function LiveSiteStep({ values, errors, onChange, onBlur, disabled }: StepFieldProps) {
  const current = usableLiveUrl(values.liveUrl);
  // The URL the token was asked for. Set when the field is left (or on
  // "Get my token"), not on every keystroke: half-typed hosts would each
  // get a token of their own.
  const [requested, setRequested] = useState<string | null>(() => current);
  const host = current ? verificationHost(current) : null;
  const active = requested !== null && host !== null && verificationHost(requested) === host;

  function request() {
    if (current) setRequested(current);
  }

  return (
    <div className="flex flex-col gap-7">
      <div className="flex flex-col gap-1.5">
        <FieldLabel htmlFor="live-url">Live site URL</FieldLabel>
        <input
          id="live-url"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          value={values.liveUrl}
          onChange={(event) => onChange("liveUrl", event.target.value)}
          onBlur={() => {
            onBlur("liveUrl");
            request();
          }}
          aria-invalid={Boolean(errors.liveUrl)}
          aria-describedby={describedBy("live-url-help", errors.liveUrl && "live-url-error")}
          disabled={disabled}
          placeholder="https://app.example.com"
          className={monoInputClasses}
        />
        <FieldHint id="live-url-help">The address people open to use your app.</FieldHint>
        <FieldError id="live-url-error" message={errors.liveUrl} />
      </div>

      <section
        aria-labelledby="verify-heading"
        className="flex min-w-0 flex-col gap-5 rounded-2xl border border-border bg-sunken/60 p-4 sm:p-5"
      >
        <div className="flex flex-col gap-1">
          <div className="flex items-center gap-1">
            <h3 id="verify-heading" className="text-base">
              Prove the site is yours
            </h3>
            <InfoTip term={TERMS.domainToken.term}>{TERMS.domainToken.plain}</InfoTip>
          </div>
          <p className="text-sm text-muted-foreground">
            We only test a live site that has a file with a token we give you. Without it, we
            skip the live site and only read your code, and the verdict cannot be Launch.
          </p>
        </div>

        {active && current ? (
          <DomainVerification liveUrl={current} disabled={disabled} />
        ) : current ? (
          <div className="flex flex-col items-start gap-2">
            <Button type="button" variant="outline" onClick={request} disabled={disabled}>
              <KeyRound aria-hidden="true" />
              Get my token
            </Button>
            <p className="text-[0.8125rem] leading-5 text-muted-foreground">
              We give you a token for {host}.
            </p>
          </div>
        ) : (
          <p className="text-[0.8125rem] leading-5 text-muted-foreground">
            Enter your live site address above to get your token.
          </p>
        )}
      </section>
    </div>
  );
}
