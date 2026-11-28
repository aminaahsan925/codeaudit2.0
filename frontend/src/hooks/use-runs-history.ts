"use client";

import { useQueries, useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import {
  getRun,
  isApiError,
  listRuns,
  type ApiError,
  type AuditRun,
} from "@/lib/api";
import { isActiveRunStatus } from "@/lib/report";
import {
  getStoredRunsServerSnapshot,
  getStoredRunsSnapshot,
  mergeRunHistory,
  subscribeToStoredRuns,
  type HistoryItem,
} from "@/lib/runs-history";

import { useAuth } from "./use-auth";
import { runQueryKey } from "./use-run";

/** The account's run list, per user so a different sign-in never sees it. */
export const accountRunsQueryKey = (subject: string) => ["account-runs", subject] as const;

/** How often the account list re-checks while one of its runs is still going. */
export const ACCOUNT_RUNS_POLL_INTERVAL_MS = 5_000;

export interface HistoryEntry extends HistoryItem {
  /** The live run, once known (from the account list or its own fetch). */
  run: AuditRun | undefined;
  /** Whether this entry's run fetch is still going or failed. */
  isLoading: boolean;
  isError: boolean;
}

/**
 * Why the account's runs are missing from the list, when they are:
 * `failed` for any API failure, `signed-out` when the session ended
 * (401) after the header said signed in.
 */
export type AccountRunsProblem = "failed" | "signed-out" | null;

export interface RunsHistory {
  /**
   * Null until the list is known: the server renders no stored runs, so
   * the first client render must agree with it, and a signed-in user's
   * account runs are waited for so rows do not jump in. After that this is
   * the merged list (possibly empty), newest first.
   */
  entries: HistoryEntry[] | null;
  /** Whether someone is signed in (false while that is still loading). */
  isSignedIn: boolean;
  /** True when the list includes the signed-in user's account runs. */
  includesAccount: boolean;
  /** Set when the user is signed in but their account runs did not load. */
  accountProblem: AccountRunsProblem;
  /** Fetches the account runs again after a failure. */
  retryAccount: () => void;
}

/** True after hydration, false during server render and the first client render. */
function useMounted(): boolean {
  return useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
}

/**
 * The history page's data. Signed out: the runs this browser created
 * (localStorage), each enriched with its live status from the public
 * GET /api/runs/{id}. Signed in: those merged with the account's runs from
 * GET /api/runs, deduped by id, newest first. If the account list fails,
 * the browser's runs still show and `accountProblem` says why. The list
 * updates live when a run is recorded in this tab or another.
 */
export function useRunsHistory(): RunsHistory {
  const mounted = useMounted();
  const auth = useAuth();
  const stored = useSyncExternalStore(
    subscribeToStoredRuns,
    getStoredRunsSnapshot,
    getStoredRunsServerSnapshot,
  );
  const subject = auth.isSignedIn ? (auth.user?.subject ?? null) : null;

  const account = useQuery<AuditRun[], ApiError>({
    queryKey: accountRunsQueryKey(subject ?? ""),
    queryFn: ({ signal }) => listRuns({ signal }),
    enabled: mounted && subject !== null,
    retry: (failureCount, error) => {
      // A 401 means the session ended; retrying will not bring it back.
      if (isApiError(error) && error.status === 401) return false;
      return failureCount < 1;
    },
    refetchInterval: (query) =>
      query.state.data?.some((run) => isActiveRunStatus(run.status))
        ? ACCOUNT_RUNS_POLL_INTERVAL_MS
        : false,
  });

  const serverRuns = subject !== null ? account.data : undefined;
  const items = mounted ? mergeRunHistory(stored, serverRuns) : [];

  const waitingForAccount = auth.isLoading || (subject !== null && account.isPending);
  const ready = mounted && !waitingForAccount;

  // Only browser-only runs need their own fetch; account runs arrive with
  // the list, so nothing is fetched by id until the list is known.
  const toFetch = ready ? items.filter((item) => !item.serverRun) : [];
  const queries = useQueries({
    queries: toFetch.map((item) => ({
      queryKey: runQueryKey(item.id),
      queryFn: ({ signal }: { signal: AbortSignal }) => getRun(item.id, { signal }),
      retry: (failureCount: number, error: unknown) => {
        // A run the API no longer knows (404) will not come back on retry.
        if (isApiError(error) && error.status === 404) return false;
        return failureCount < 1;
      },
    })),
  });
  const queryById = new Map(toFetch.map((item, index) => [item.id, queries[index]]));

  const entries: HistoryEntry[] | null = ready
    ? items.map((item) => {
        if (item.serverRun) {
          return { ...item, run: item.serverRun, isLoading: false, isError: false };
        }
        const query = queryById.get(item.id);
        return {
          ...item,
          run: query?.data,
          isLoading: query?.isPending ?? false,
          isError: query?.isError ?? false,
        };
      })
    : null;

  let accountProblem: AccountRunsProblem = null;
  if (subject !== null && account.isError && !account.data) {
    accountProblem = account.error.status === 401 ? "signed-out" : "failed";
  }

  return {
    entries,
    isSignedIn: subject !== null,
    includesAccount: subject !== null && account.isSuccess,
    accountProblem,
    retryAccount: () => void account.refetch(),
  };
}
