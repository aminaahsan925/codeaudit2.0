import { isApiError } from "@/lib/api";

export interface SignInMessage {
  title: string;
  detail: string;
}

/**
 * Codes the backend puts in `/sign-in?error=` after a failed Google
 * sign-in. Anything else falls back to the generic message.
 */
const CALLBACK_MESSAGES: Record<string, SignInMessage> = {
  google_failed: {
    title: "Google sign-in did not finish",
    detail:
      "Try again. If it keeps failing, check that your browser allows cookies for this site.",
  },
  state_mismatch: {
    title: "Your sign-in expired",
    detail:
      "The sign-in took too long or was started in another tab. Start again with the button below.",
  },
  email_unverified: {
    title: "Your Google email address is not verified",
    detail:
      "Verify the address in your Google account, then sign in again. You can also run an audit without an account.",
  },
};

const UNKNOWN_CALLBACK_MESSAGE: SignInMessage = {
  title: "Sign-in did not finish",
  detail: "Something went wrong while signing you in. Try again.",
};

/** The message for a `?error=` code, or null when there is no error. */
export function callbackErrorMessage(code: string | null | undefined): SignInMessage | null {
  if (!code) return null;
  return Object.hasOwn(CALLBACK_MESSAGES, code)
    ? CALLBACK_MESSAGES[code]!
    : UNKNOWN_CALLBACK_MESSAGE;
}

/** Plain-English text for a failed demo sign-in. */
export function demoErrorMessage(error: unknown): string {
  if (!isApiError(error)) return "Sign-in failed. Try again.";
  switch (error.code) {
    case "cookie_blocked":
      return error.message;
    case "not_found":
      return "Demo sign-in is turned off on this server. Reload the page to see the current sign-in options.";
    case "rate_limited":
      return "Too many sign-in attempts. Wait a minute, then try again.";
    case "csrf_failed":
      return "Your browser blocked the security cookie for this site. Allow cookies for this site and try again.";
    case "network_error":
    case "timeout":
      return "Could not reach LaunchAudit. Check your connection and try again.";
    default:
      return "Sign-in failed. Try again.";
  }
}
