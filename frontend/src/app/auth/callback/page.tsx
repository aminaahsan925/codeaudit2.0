"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { meQueryKey } from "@/hooks/use-auth";
import { getMe } from "@/lib/api";
import { DEFAULT_SIGNED_IN_PATH, notifySessionChanged } from "@/lib/session";

/**
 * Landing page for the backend's redirect after Google sign-in. The
 * session arrives as an HttpOnly cookie on that redirect, never in the
 * URL, so this page only asks the backend who is signed in: success opens
 * the reports, anything else returns to the sign-in page with an error.
 */
export default function AuthCallbackPage() {
  const router = useRouter();
  const queryClient = useQueryClient();

  useEffect(() => {
    let cancelled = false;
    getMe()
      .then((me) => {
        if (cancelled) return;
        queryClient.setQueryData(meQueryKey, me);
        notifySessionChanged();
        router.replace(DEFAULT_SIGNED_IN_PATH);
      })
      .catch(() => {
        if (!cancelled) router.replace("/sign-in?error=google_failed");
      });
    return () => {
      cancelled = true;
    };
  }, [queryClient, router]);

  return (
    <main
      id="main"
      tabIndex={-1}
      className="container-page flex min-h-dvh items-center justify-center py-16 outline-none"
    >
      <p role="status" className="text-muted-foreground">
        Signing you in...
      </p>
    </main>
  );
}
