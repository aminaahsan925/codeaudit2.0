"use client";

import { useSearchParams } from "next/navigation";

import { ButtonLink } from "@/components/button-link";
import { SignInButton } from "@/components/sign-in-button";
import { Skeleton } from "@/components/ui/skeleton";
import { useProviders } from "@/hooks/use-auth";
import { safeNextPath } from "@/lib/session";

import { callbackErrorMessage } from "./sign-in-messages";
import { SignInNotice } from "./sign-in-notice";

/**
 * Everything below the sign-in heading. Reads `?error=` (set by the
 * backend after a failed Google sign-in) and `?next=` (where to go after
 * signing in), so it renders inside a Suspense boundary.
 */
export function SignInOptions() {
  const params = useSearchParams();
  const callbackError = callbackErrorMessage(params.get("error"));
  const next = safeNextPath(params.get("next"));
  const providers = useProviders();
  const noProviders =
    providers.isSuccess && !providers.data.google && !providers.data.demo;

  return (
    <div className="flex flex-col">
      {callbackError ? (
        <SignInNotice tone="error" title={callbackError.title} className="mb-6">
          {callbackError.detail}
        </SignInNotice>
      ) : null}

      <SignInButton next={next} />

      {noProviders ? null : (
        <div className="mt-6 flex items-center gap-3 text-sm text-muted-foreground">
          <span aria-hidden="true" className="h-px flex-1 bg-border" />
          or
          <span aria-hidden="true" className="h-px flex-1 bg-border" />
        </div>
      )}

      <ButtonLink href="/audits/new" size="lg" className="mt-6 w-full">
        {noProviders ? "Run an audit" : "Continue without an account"}
      </ButtonLink>
      <p className="mt-3 text-[0.8125rem] text-muted-foreground">
        Without an account, you open each report from its link. Keep the link safe.
      </p>
    </div>
  );
}

/** Same footprint as SignInOptions, shown until the search params resolve. */
export function SignInOptionsSkeleton() {
  return (
    <div aria-hidden="true" className="flex flex-col">
      <Skeleton className="h-11 w-full rounded-xl" />
      <Skeleton className="mt-3 h-4 w-3/4" />
      <Skeleton className="my-6 h-px w-full" />
      <Skeleton className="h-11 w-full rounded-xl" />
      <Skeleton className="mt-3 h-4 w-5/6" />
    </div>
  );
}
