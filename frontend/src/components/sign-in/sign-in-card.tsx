import { Suspense } from "react";

import { LogoMark } from "@/components/wordmark";

import { SignInOptions, SignInOptionsSkeleton } from "./sign-in-options";

/**
 * Sign-in card: any error from a failed Google sign-in, the sign-in
 * options the backend offers (Google, or the labelled demo sign-in), and
 * continuing without an account.
 */
export function SignInCard() {
  return (
    <section
      aria-labelledby="sign-in-heading"
      className="flex w-full max-w-[26rem] flex-col rounded-2xl border border-border bg-card p-6 shadow-card sm:p-8"
    >
      <LogoMark className="size-8" />
      <h1 id="sign-in-heading" className="mt-6 text-3xl text-foreground">
        Sign in to LaunchAudit
      </h1>
      <p className="mt-2 text-base text-muted-foreground">
        An account keeps all your reports in one place.
      </p>

      <div className="mt-8">
        <Suspense fallback={<SignInOptionsSkeleton />}>
          <SignInOptions />
        </Suspense>
      </div>
    </section>
  );
}
