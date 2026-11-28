import type { components } from "@/types/api";

import { apiClient, apiRequest, type RequestOptions } from "./client";

/** The token to serve and the one address it must be served at. */
export type DomainVerificationTicket = components["schemas"]["DomainVerificationTicket"];
/** Result of fetching the token file now. */
export type DomainVerificationStatus = components["schemas"]["DomainVerificationStatus"];

/**
 * POST /api/domains/verification: the server-issued token for the live
 * URL's host. The token belongs to the signed-in user (or the guest) and
 * the host, and the same one comes back while it is still valid. Only the
 * host of `url` is used.
 */
export async function requestDomainVerification(
  url: string,
  options?: RequestOptions,
): Promise<DomainVerificationTicket> {
  return apiRequest(
    ({ signal }) =>
      apiClient.POST("/api/domains/verification", {
        signal,
        body: { url: url.trim() },
      }),
    options,
  );
}

/**
 * POST /api/domains/verification/check: fetches the token file now and
 * says whether it holds the token. Optional: every run checks on its own.
 */
export async function checkDomainVerification(
  url: string,
  options?: RequestOptions,
): Promise<DomainVerificationStatus> {
  return apiRequest(
    ({ signal }) =>
      apiClient.POST("/api/domains/verification/check", {
        signal,
        body: { url: url.trim() },
      }),
    // The backend fetches the live site before answering.
    { ...options, timeoutMs: options?.timeoutMs ?? 20_000 },
  );
}
