"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useCallback, useEffect } from "react";

import {
  ApiError,
  demoLogin,
  getMe,
  getProviders,
  isApiError,
  logout,
  type MeResponse,
  type ProvidersResponse,
} from "@/lib/api";
import {
  DEFAULT_SIGNED_IN_PATH,
  notifySessionChanged,
  SESSION_CHANGED_EVENT,
} from "@/lib/session";

export const providersQueryKey = ["auth", "providers"] as const;
export const meQueryKey = ["auth", "me"] as const;

/** Which sign-in options the backend currently offers. */
export function useProviders() {
  return useQuery<ProvidersResponse, ApiError>({
    queryKey: providersQueryKey,
    queryFn: ({ signal }) => getProviders({ signal }),
    // One quick retry: the sign-in page waits on this, so fail fast and
    // show its "Try again" state instead of several silent retries.
    retry: 1,
    staleTime: 5 * 60_000,
  });
}

/**
 * The signed-in user, or null for a guest. The session lives in an HttpOnly
 * cookie, so this query always runs: a 401 just means nobody is signed in.
 * Sign-in and sign-out update the query, so the header follows at once.
 */
export function useAuth() {
  const queryClient = useQueryClient();
  const query = useQuery<MeResponse, ApiError>({
    queryKey: meQueryKey,
    queryFn: ({ signal }) => getMe({ signal }),
    retry: false,
    staleTime: 5 * 60_000,
  });

  useEffect(() => {
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: meQueryKey });
    };
    window.addEventListener(SESSION_CHANGED_EVENT, refresh);
    return () => window.removeEventListener(SESSION_CHANGED_EVENT, refresh);
  }, [queryClient]);

  return {
    user: query.data ?? null,
    isSignedIn: query.isSuccess,
    isLoading: query.isPending,
  };
}

/**
 * Asks the backend who is signed in right after a sign-in. A 401 here
 * means the sign-in worked but the browser dropped the session cookie.
 */
export async function confirmSession(): Promise<MeResponse> {
  try {
    return await getMe();
  } catch (error) {
    if (isApiError(error) && error.status === 401) {
      throw new ApiError(
        "cookie_blocked",
        "Your browser blocked the sign-in cookie. Allow cookies for this site and try again.",
        { status: 401, cause: error },
      );
    }
    throw error;
  }
}

/**
 * Signs in the clearly-labelled demo user, confirms the session stuck with
 * /api/auth/me, then opens `next` (a path already checked by safeNextPath).
 * Failures surface as an ApiError on the mutation, including
 * `cookie_blocked` when /me is still 401 after a successful sign-in.
 */
export function useDemoLogin(next: string = DEFAULT_SIGNED_IN_PATH) {
  const queryClient = useQueryClient();
  const router = useRouter();
  return useMutation<MeResponse, ApiError, void>({
    mutationFn: async () => {
      await demoLogin();
      return confirmSession();
    },
    onSuccess: (me) => {
      queryClient.setQueryData(meQueryKey, me);
      notifySessionChanged();
      router.push(next);
    },
  });
}

/** Signs out: tells the backend (which clears the session cookie), goes home. */
export function useSignOut() {
  const queryClient = useQueryClient();
  const router = useRouter();
  return useCallback(async () => {
    try {
      await logout();
    } catch {
      // Signing out locally regardless; the cookie is cleared either way.
    }
    notifySessionChanged();
    queryClient.removeQueries({ queryKey: meQueryKey });
    router.replace("/");
  }, [queryClient, router]);
}
