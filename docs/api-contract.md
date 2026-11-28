# API contract

All endpoints live under `/api`. The browser calls them on the frontend's
own origin: `frontend/next.config.ts` rewrites `/api/:path*` to
`${BACKEND_URL}/api/:path*`, so cookies are first-party and the browser
never needs the backend's address. Direct backend URL (local):
`http://localhost:8000`.

OpenAPI schema: `GET /api/openapi.json`, interactive docs at `/api/docs`
(both disabled in production). Frontend types are generated from
`backend/openapi.json` with `pnpm gen:api`; this document describes intent,
the OpenAPI schema is the machine-readable truth.

## Conventions

- JSON only, `snake_case` fields, timestamps in ISO 8601 UTC (`2026-11-23T18:00:00Z`).
- IDs are UUID v4 strings.
- Request bodies larger than `MAX_REQUEST_BYTES` (default 10 MB) are rejected with `413`.

### Authentication and cookies

A request is authenticated by an `Authorization: Bearer <session token>`
header (API clients, tests) or, in the browser, by the session cookie.
The header wins when both are present. A presented token that does not
verify is `401`, never silently treated as a guest.

| Cookie | Attributes | Purpose |
|---|---|---|
| `launchaudit_session` | HttpOnly, SameSite=Lax, Path=/, host-only (no Domain), Secure in production, 30 days | Session token. Never in a URL, body or JS storage. |
| `launchaudit_csrf` | readable (not HttpOnly), SameSite=Lax, Path=/, host-only, Secure in production, 30 days | CSRF double-submit token. |
| `launchaudit_oauth` | HttpOnly, SameSite=Lax, Path=/api/auth/google, Secure in production, 10 minutes | Signed Google sign-in flow (state, PKCE verifier, nonce). Single use. |

### CSRF

Applies to `POST`, `PUT`, `PATCH` and `DELETE` requests.

1. Every such request: if an `Origin` header is sent, it must be a
   `CORS_ORIGINS` entry, `FRONTEND_URL`, or the API's own origin. This
   also blocks cross-site sign-in (login CSRF) for guests.
2. Requests that carry the `launchaudit_session` cookie must also send an
   `X-CSRF-Token` header equal to the `launchaudit_csrf` cookie. Requests
   without the cookie (guests, Bearer clients) skip this check.

Otherwise: `403` with code `csrf_failed`. Get the token from the cookie,
or from `GET /api/auth/csrf`.

### Access to runs

- A run with an owner (created while signed in) is visible only to that
  owner. Anyone else, signed in or not, gets `404 not_found`, the same as
  a missing run, on the run, its report, PDF, artifacts and rerun.
- A guest run (no owner) is readable by its id.
- A run's `share_token` opens the shared report
  (`/api/reports/shared/{token}`), and the PDF and artifacts with
  `?token=<share_token>`.

### Error format

Every non-2xx response has this shape. No stack traces or internal details are ever included.

```json
{ "error": { "code": "not_found", "message": "Resource not found." } }
```

| HTTP | `code` | When |
|---|---|---|
| 400 | `bad_request` | Malformed request, or a rule in the message (e.g. zip upload gone) |
| 401 | `unauthorized` | Missing or invalid session token |
| 403 | `forbidden` | Authenticated but not allowed |
| 403 | `csrf_failed` | Cookie request without a matching `X-CSRF-Token`, or an untrusted `Origin` |
| 404 | `not_found` | Unknown route or resource, or a run the caller does not own |
| 404 | `artifact_missing` | Screenshot was recorded but is no longer stored |
| 405 | `method_not_allowed` | Wrong HTTP method |
| 413 | `payload_too_large` | Body over the size limit |
| 422 | `validation_error` | Body/query failed validation |
| 429 | `rate_limited` | Hourly limit reached: audit runs (per user, or per client IP for guests; demo users count against both), demo sign-ins per client IP (`DEMO_LOGIN_RATE_LIMIT_PER_HOUR`, default 5), domain token requests and checks per caller (`DOMAIN_TOKEN_RATE_LIMIT_PER_HOUR`, `DOMAIN_CHECK_RATE_LIMIT_PER_HOUR`, default 30 each) |
| 500 | `internal_error` | Unexpected server error (logged server-side) |

## Health

### `GET /api/health`

Public liveness check. Does not touch the database.

```json
{ "status": "ok", "version": "0.1.0" }
```

## Auth

Sign-in is optional: guests can run audits. See `google-signin-setup.md`
for the Google Cloud setup.

### `GET /api/auth/providers`

Public. Which sign-in options work in this deployment:

```json
{ "google": true, "demo": false }
```

`google`: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `SESSION_SECRET`
are set. `demo`: `SESSION_SECRET` is set, and either the environment is
not production or `DEMO_LOGIN_ENABLED=true`.

### `GET /api/auth/csrf`

Returns `{ "csrf_token": "..." }` and (re)sets the `launchaudit_csrf`
cookie. An existing well-formed token is kept, so tabs never invalidate
each other.

### `GET /api/auth/google/login`

`302` to Google (`response_type=code`, `scope=openid email profile`,
`prompt=select_account`, `state`, `nonce`, PKCE `S256` challenge) and sets
the `launchaudit_oauth` cookie. `404` when Google sign-in is not available.

### `GET /api/auth/google/callback`

Google sends the browser here with `code` and `state`. The backend checks
the flow cookie against `state`, swaps the code (with the PKCE verifier),
verifies the ID token locally (signature, audience, issuer, expiry, nonce,
verified email) and upserts the user. The flow cookie is deleted either way.

- Success: sets the session and a fresh CSRF cookie, `302` to
  `{FRONTEND_URL}/auth/callback`. No token in the URL.
- Failure: `302` to `{FRONTEND_URL}/sign-in?error=<code>`, where code is
  `google_failed`, `state_mismatch` or `email_unverified`. Never a raw
  JSON error page.

Redirect URI: `GOOGLE_REDIRECT_URI`, or `FRONTEND_URL` +
`/api/auth/google/callback` when unset.

### `POST /api/auth/demo-login`

Creates a brand-new demo user each time (so demo visitors never share
runs), sets the session and CSRF cookies, and returns:

```json
{ "demo": true, "user": { "id": "...", "email": "demo-<hex>@...", "name": "...", "picture_url": null, "demo": true } }
```

The token is never in the body. `404` in production unless
`DEMO_LOGIN_ENABLED=true`, and in every environment when `SESSION_SECRET`
is unset.

### `POST /api/auth/logout`

Expires the session and CSRF cookies. Returns `{ "signed_out": true }`.
Needs `X-CSRF-Token` when called with the session cookie.

### `GET /api/auth/me`

The signed-in user, or `401`:

```json
{ "subject": "<user-id>", "email": "amina@example.com", "name": "Amina", "picture_url": null, "demo": false }
```

`subject` is the user id, the owner key of their runs (`dev` for the
development token stub, never accepted in production).

## Domain verification

Live checks and the journey run only for a verified host. The server
issues the token; a client-supplied token is never accepted. Tokens are
scoped to (host, owner); guests share one token per host. An unverified
token expires after 7 days.

### `POST /api/domains/verification`

Body: `{ "url": "https://app.example.com" }` (only the host is used).
Returns the caller's token, created or reused while still valid:

```json
{ "host": "app.example.com", "token": "launchaudit-verify-...", "file_url": "https://app.example.com/.well-known/launchaudit-verification.txt", "expires_at": "...", "verified": false }
```

Serve the token as a line of the file at `file_url`. HTTPS only, no
redirects followed; the meta-tag method is gone.

### `POST /api/domains/verification/check`

Same body. Fetches `file_url` now (through the SSRF-safe client) and
records the result:

```json
{ "host": "app.example.com", "file_url": "...", "verified": true, "verified_at": "..." }
```

Optional: every run re-fetches the file itself, so removing it unverifies
the host.

## Domain schemas

### Finding

One problem found by any engine, with the evidence that proves it.

| Field | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `rule_id` | string | Engine rule, e.g. `python.lang.security.audit.subprocess-shell-true` |
| `engine` | enum | `native`, `semgrep`, `gitleaks`, `osv`, `vibe`, `live`, `journey`, `ai` |
| `category` | enum | `secrets`, `injection`, `auth`, `access_control`, `config`, `dependency`, `ssrf`, `xss`, `data_exposure`, `other` |
| `severity` | enum | `critical`, `high`, `medium`, `low` |
| `confidence` | enum | `high`, `medium`, `low`. Findings from test-like paths are `low` and carry a note in `evidence.notes` |
| `cwe` | string \| null | e.g. `CWE-78` |
| `title` | string | One-line human summary |
| `file` | string \| null | Repo-relative path (null for live-only findings) |
| `start_line` | int \| null | 1-based |
| `end_line` | int \| null | 1-based, inclusive |
| `snippet` | string \| null | Code excerpt, secrets masked |
| `trace` | TraceStep[] | Data-flow steps from source to sink, may be empty |
| `evidence` | object | Engine-specific proof, see below |
| `ai_verdict` | object \| null | `{ "verdict": "confirmed" \| "likely_false_positive" \| "needs_review", "reason": string, "quoted_code": string }` |
| `fix_guidance` | string \| null | Markdown |
| `status` | enum | `open`, `fixed`, `ignored`, `false_positive` |

`TraceStep`: `{ "file": string, "line": int, "snippet": string, "label": string }`.

`evidence` (all keys optional):

```json
{
  "http": { "method": "GET", "url": "https://app.example.com/api/users", "status": 200,
            "request_headers": {}, "response_headers": {}, "body_excerpt": "..." },
  "screenshot_url": "/api/runs/{run_id}/artifacts/{name}.png",
  "secret_preview": "sk_live_••••",
  "package": { "name": "lodash", "version": "4.17.20", "advisory": "GHSA-..." },
  "notes": "..."
}
```

### AuditRun

| Field | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `project_name` | string | |
| `repo_url` | string \| null | GitHub URL, or null for zip uploads |
| `live_url` | string \| null | Only checked after domain ownership is verified |
| `status` | enum | `queued`, `running`, `succeeded`, `failed`, `cancelled` |
| `progress` | int | 0-100 |
| `verdict` | enum \| null | `launch`, `fix_first`, `do_not_launch` (null until finished) |
| `risk_score` | number \| null | 0.0-10.0, one decimal |
| `started_at` | datetime \| null | |
| `finished_at` | datetime \| null | |
| `error` | string \| null | Safe, user-facing message when `status = failed` (including timeouts and stale runs) |
| `share_token` | string \| null | Unguessable share-link token. Null in shared reports |
| `is_guest` | boolean | True when the run was created without a session |
| `journey_steps` | object[] \| null | Stored journey steps (`name`, `status`, `screenshot`, `error`) |
| `previous_run_id` | uuid \| null | The run this one reran, if any |
| `domain_verified` | boolean | Whether the live URL's host was verified for this run |
| `heartbeat_at` | datetime \| null | Last sign of life from the runner |
| `code_checked` | boolean | The code scan ran |
| `live_checked` | boolean | The live checks ran |
| `live_skipped_reason` | enum \| null | `no_live_url`, `domain_not_verified`, `live_checks_failed` |
| `journey_ran` | boolean | The user journey ran |
| `journey_skipped_reason` | enum \| null | `no_live_url`, `domain_not_verified`, `no_test_login`, `journey_failed`, `no_shop_signup` |

A queued or running run is failed with a reason when its heartbeat is
older than `RUN_STALE_AFTER_SECONDS` or it has run longer than
`RUN_TIMEOUT_SECONDS`. On startup, runs left active by a previous process
are failed.

### ReportResponse

| Field | Type | Notes |
|---|---|---|
| `run` | AuditRun | |
| `findings` | Finding[] | Fix-first order |
| `counts` | object | Count per severity |
| `journey_steps` | object[] | `name`, `status`, `screenshot_url`, `error` |
| `previous_risk_score` | number \| null | Reruns only |
| `resolved_findings` | Finding[] | Reruns only |
| `score_change` | number \| null | Reruns only |
| `coverage_notes` | string[] | What was not checked, e.g. "Live site not checked: domain not verified". Empty when everything asked for was checked |
| `verdict_reason` | string \| null | Why the verdict is stricter than the score, e.g. a live URL was given but not checked (verdict capped at `fix_first`) |
| `excluded_from_score` | int | Findings shown but not counted (tests, fixtures, examples, vendored code) |

## Audit runs and reports

### `POST /api/runs`

Multipart form. Creates a run and starts the pipeline in the background.
Guests need no session; a signed-in caller owns the run. Rate-limited
(`AUDIT_RATE_LIMIT_PER_HOUR`, default 10) per user id, or per client IP for
guests (read from `X-Forwarded-For` using `TRUSTED_PROXY_HOPS`).

Form fields: `project_name` (required), `repo_url` (https github.com URL),
`live_url`, `zip_file` (a `.zip`), `journey_email`, `journey_password`.
One of `repo_url` or `zip_file` is required; journey credentials come as a
pair or not at all (`400`). Journey credentials are held in memory for the
run only, never stored. There is no `domain_token` field: the run uses the
server-issued token stored for the live URL's host and owner. Returns
`201` with the `AuditRun` (`status = queued`).

### `GET /api/runs`

Authenticated (`401` otherwise). Runs owned by the caller, newest first.

### `GET /api/runs/{run_id}`

The `AuditRun` with current `status` and `progress`. Owner only for owned
runs, by id for guest runs (see Access to runs).

### `POST /api/runs/{run_id}/rerun`

Optional JSON body: `{ "journey_email": "...", "journey_password": "..." }`.
Creates a new run from the original's project name, repo URL and live URL
(zip reruns reuse the stored upload; `400` if it is gone). No
`domain_token`. The rerun keeps the original's owner and records
`previous_run_id`. Same access as the run; rate-limited. Returns `201`.

### `GET /api/runs/{run_id}/artifacts/{name}`

A stored journey screenshot PNG (`step-01-signup.png` ..
`step-04-checkout.png`). Owner, guest run by id, or `?token=<share_token>`.
Any other name, or no access: `404 not_found`. A screenshot that is no
longer stored: `404 artifact_missing`. The upload zip is never served.

### `GET /api/runs/{run_id}/report`

The full `ReportResponse`. Same access as the run.

### `GET /api/reports/shared/{token}`

Public. The `ReportResponse` for the run with that share token, with
`run.share_token` set to null. `404` for an unknown token.

### `GET /api/runs/{run_id}/report.pdf`

The report as a PDF download. Allowed for the owner or with
`?token=<share_token>`. A non-owner of an owned run gets `404`; a guest
run without a matching share token gets `401`.
