"use client";

import { SignInNotice } from "@/components/sign-in/sign-in-notice";
import { demoErrorMessage } from "@/components/sign-in/sign-in-messages";
import { useAuth, useDemoLogin, useProviders } from "@/hooks/use-auth";
import { googleLoginUrl } from "@/lib/api";
import { DEFAULT_SIGNED_IN_PATH } from "@/lib/session";
import { cn } from "@/lib/utils";

import { ButtonLink } from "./button-link";
import { Button, buttonVariants } from "./ui/button";
import { Skeleton } from "./ui/skeleton";

/**
 * The sign-in options the backend offers: "Continue with Google" when
 * Google is configured, the clearly-labelled demo sign-in otherwise.
 * Signing in is optional: guests can run audits without it.
 *
 * `next` is where a successful demo sign-in goes. Pass a path that has
 * already been through safeNextPath.
 */
export function SignInButton({ next = DEFAULT_SIGNED_IN_PATH }: { next?: string }) {
  const { user, isSignedIn } = useAuth();
  const providers = useProviders();
  const demoLogin = useDemoLogin(next);

  if (isSignedIn && user) {
    return (
      <div className="flex flex-col items-start gap-3">
        <p className="text-sm text-muted-foreground">
          Signed in as {user.name ?? user.email}
          {user.demo ? " (demo account)" : ""}
        </p>
        <ButtonLink href={next} variant="outline" size="lg" className="w-full">
          {next === DEFAULT_SIGNED_IN_PATH ? "Open your reports" : "Continue"}
        </ButtonLink>
      </div>
    );
  }

  if (providers.isPending) {
    return (
      <div className="flex flex-col gap-3">
        <Button variant="outline" size="lg" disabled className="w-full">
          Sign in
        </Button>
        <Skeleton aria-hidden="true" className="h-4 w-3/4" />
      </div>
    );
  }

  if (providers.isError || !providers.data) {
    return (
      <SignInNotice tone="error" title="Sign-in options did not load">
        LaunchAudit could not be reached.{" "}
        <button
          type="button"
          onClick={() => void providers.refetch()}
          className="font-semibold underline underline-offset-4 outline-none focus-visible:rounded-sm focus-visible:ring-3 focus-visible:ring-ring/50"
        >
          Try again
        </button>
      </SignInNotice>
    );
  }

  const { google, demo } = providers.data;

  if (!google && !demo) {
    return (
      <SignInNotice tone="info" title="Sign-in isn't available right now.">
        You can still run an audit without an account.
      </SignInNotice>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      {google ? (
        /* A plain link, not next/link: the backend answers with a redirect
           to Google, so this must be a full-page navigation. */
        <a
          href={googleLoginUrl()}
          className={cn(buttonVariants({ variant: "outline", size: "lg" }), "w-full")}
        >
          Continue with Google
        </a>
      ) : null}

      {demo ? (
        <>
          <Button
            variant="outline"
            size="lg"
            className="w-full"
            onClick={() => demoLogin.mutate()}
            disabled={demoLogin.isPending}
            aria-busy={demoLogin.isPending || undefined}
          >
            {demoLogin.isPending ? "Signing in..." : "Demo sign-in"}
          </Button>
          <p className="text-sm text-muted-foreground">
            Demo sign-in uses one shared demo account, not your own. Anyone using
            the demo can see audits saved there.
          </p>
        </>
      ) : null}

      {demoLogin.isError ? (
        <SignInNotice tone="error" title="Demo sign-in failed">
          {demoErrorMessage(demoLogin.error)}
        </SignInNotice>
      ) : null}
    </div>
  );
}
