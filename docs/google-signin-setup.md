# Google sign-in setup

LaunchAudit signs users in with Google (OAuth2 code flow). Until this is set
up, the app still works fully: guests can run audits, and the home page
offers a clearly-labelled demo sign-in instead. Setting up Google turns the
demo sign-in off automatically.

No Google OAuth client exists yet. These steps create one.

## 1. Create the OAuth client in Google Cloud

1. Open the [Google Cloud console](https://console.cloud.google.com/) and
   sign in with a Google account you control.
2. Create a project (or pick an existing one). Any name works, e.g.
   `LaunchAudit`.
3. Go to **APIs & Services > OAuth consent screen** and fill in the
   required fields (app name, user support email, developer contact email).
   For a judges-only demo, **External** user type with the app in testing
   mode is fine; add the demo users under **Test users** if testing mode
   asks for them. No scopes beyond the defaults are needed: LaunchAudit
   asks Google only for `openid`, `email` and `profile`.
4. Go to **APIs & Services > Credentials > Create Credentials > OAuth
   client ID**.
5. Choose application type **Web application**.
6. Under **Authorized JavaScript origins**, add the frontend origin, and
   under **Authorized redirect URIs**, add the callback on the frontend
   domain. The browser only ever talks to the frontend; Next.js forwards
   `/api/*` to the backend, so the callback lives on the frontend origin:
   - Local development: origin `http://localhost:3000`, redirect URI
     `http://localhost:3000/api/auth/google/callback`
   - Production: origin `https://<frontend domain>` (for example
     `https://launchaudit-taupe.vercel.app`), redirect URI
     `https://<frontend domain>/api/auth/google/callback`
   The redirect URI must match exactly, including the path; Google rejects
   the login if it does not.
7. Click **Create**. Google shows a **Client ID** and a **Client secret**.
   Copy both now; the secret is only shown once.

## 2. Set the backend environment variables

On the machine or host that runs the backend, set these two variables:

```env
GOOGLE_CLIENT_ID=<the client ID from step 7>
GOOGLE_CLIENT_SECRET=<the client secret from step 7>
```

`GOOGLE_REDIRECT_URI` is optional: by default the backend uses
`{FRONTEND_URL}/api/auth/google/callback`. Set it only if the redirect
URI differs from that (it must be https in production).

For local development, put them in `backend/.env` (never commit that file;
it is gitignored). On the production host, set them in the host's own
environment settings. Restart the backend after changing them.

Two related variables:

- `SESSION_SECRET`: a random string of at least 32 characters. Sessions
  cannot be issued without it (Google login and demo login both return
  404). In production, Google configured without `SESSION_SECRET` is a
  startup error, so a deploy can never silently offer no sign-in. Generate
  one with, for example,
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- `FRONTEND_URL`: the frontend origin. The backend builds the Google
  redirect URI from it and sends the browser to `{FRONTEND_URL}/auth/callback`
  after sign-in. Default `http://localhost:3000`; in production set it to
  the deployed frontend origin (https, no path).

## 3. Check it works

1. Open the frontend sign-in page and confirm it shows **Sign in with
   Google**.
2. Sign in. You should land on your reports with your name in the header.
3. Run an audit while signed in: it is saved to your account instead of
   as a guest run.
4. If sign-in fails you land on `/sign-in?error=google_failed`,
   `state_mismatch` or `email_unverified` with a message explaining it.

## How it works (summary)

- `GET /api/auth/google/login` stores a random `state`, PKCE verifier and
  nonce in a short-lived HttpOnly cookie (`launchaudit_oauth`, 10 minutes,
  single use) and redirects to Google.
- `GET /api/auth/google/callback` checks `state` against that cookie,
  swaps the code (with the PKCE verifier) for tokens, verifies the ID token
  locally against Google's signing keys (signature, audience, issuer,
  expiry, nonce, verified email), creates or updates the user by Google
  subject id, and sets the session cookie.
- The session cookie (`launchaudit_session`) is HttpOnly, SameSite=Lax,
  Path=/, host-only and Secure in production. It is never in a URL or in
  JavaScript storage. State-changing requests also send an `X-CSRF-Token`
  header matching the readable `launchaudit_csrf` cookie.
- Demo sign-in creates a fresh demo user each time. In production it is
  off unless `DEMO_LOGIN_ENABLED=true`.
