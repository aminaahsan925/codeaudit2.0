"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  checkDomainVerification,
  requestDomainVerification,
  type ApiError,
  type DomainVerificationStatus,
  type DomainVerificationTicket,
} from "@/lib/api";
import { verificationHost } from "@/lib/audit-form";

export const domainVerificationQueryKey = (host: string) =>
  ["domain-verification", host] as const;

/**
 * The server-issued verification token for the live URL's host. Pass null
 * until there is a valid URL to ask about. Keyed by host, because the token
 * belongs to the host: editing the path does not ask again. The backend
 * hands back the same token while it is valid, so a cached one stays good.
 */
export function useDomainVerification(liveUrl: string | null) {
  const host = liveUrl ? verificationHost(liveUrl) : null;
  return useQuery<DomainVerificationTicket, ApiError>({
    queryKey: domainVerificationQueryKey(host ?? ""),
    queryFn: ({ signal }) => requestDomainVerification(liveUrl as string, { signal }),
    enabled: host !== null,
    staleTime: 5 * 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

/**
 * Checks the token file now. A result updates the cached ticket, so every
 * view of the same host (the live-site step and Review) agrees on whether
 * it is verified.
 */
export function useCheckDomainVerification() {
  const queryClient = useQueryClient();
  return useMutation<DomainVerificationStatus, ApiError, string>({
    mutationFn: (liveUrl) => checkDomainVerification(liveUrl),
    onSuccess: (status, liveUrl) => {
      const host = verificationHost(liveUrl);
      if (host === null) return;
      queryClient.setQueryData<DomainVerificationTicket>(
        domainVerificationQueryKey(host),
        (ticket) => (ticket ? { ...ticket, verified: status.verified } : ticket),
      );
    },
  });
}
