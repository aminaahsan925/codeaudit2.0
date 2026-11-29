# Deploying the frontend on Vercel

The frontend is a Next.js app in `frontend/`. The browser only calls
same-origin `/api/*`; `next.config.ts` rewrites those requests to
`${BACKEND_URL}/api/*` on the server. No secrets live in the frontend.

## Project settings (Settings > General / Build and Deployment)

| Setting | Value |
|---|---|
| Production Branch (Settings > Git) | `main` |
| Framework Preset | Next.js |
| Root Directory | `frontend` |
| Node.js Version | `24.x` (`package.json` has `"engines": { "node": ">=24" }`) |
| Install Command | default (Vercel runs `pnpm install` because of `pnpm-lock.yaml`) |
| Build Command | default (`pnpm build`, which runs `next build`) |
| Output Directory | default (Next.js) |

Do not set `ENABLE_EXPERIMENTAL_COREPACK`: the pinned pnpm 12 is a native
executable that corepack cannot start.

## Environment variables (Settings > Environment Variables)

Set for **Production** and **Preview**:

| Name | Value | Required |
|---|---|---|
| `BACKEND_URL` | `https://launchaudit-api.whitetree-e69eecc8.centralindia.azurecontainerapps.io` | Recommended. If missing, the build prints a warning naming `BACKEND_URL` and uses this same default. An invalid value fails the build with a message naming it. No trailing slash, no `/api`. |

Remove if present:

| Name | Why |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | Old name. Still read as a fallback when `BACKEND_URL` is missing, but nothing else uses it. |

Not read by the frontend (backend settings, set in Azure, not Vercel):
`FRONTEND_URL` = `https://launchaudit-taupe.vercel.app`, `CORS_ORIGINS` =
`https://launchaudit-taupe.vercel.app`, `SESSION_SECRET` (set by owner),
`DATABASE_URL` (set by owner), `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`
(set by owner). Adding `FRONTEND_URL` to Vercel is harmless but has no effect.

`NODE_ENV` is set by Vercel; do not set it.

## Build-time vs runtime

| Variable | Build time | Runtime | Notes |
|---|---|---|---|
| `NODE_ENV` | yes | yes | Set by Vercel/Next. |
| `BACKEND_URL` | yes | yes | Read by `next.config.ts` (`src/lib/env.ts` `serverEnv()`); the rewrite destination is fixed at build time, so redeploy after changing it. |
| `NEXT_PUBLIC_API_BASE_URL` | yes | no | Legacy fallback for `BACKEND_URL` only. |

## Why Git deploys fail today (29 Nov 2026)

Every deploy Vercel started from a GitHub push has failed since at least
26 Nov 2026, including the owner's own commits. Each one fails about 4
seconds after it starts, before any install or build step could run. The same
commits build cleanly with `NODE_ENV=production pnpm build` in `frontend/`,
with or without env vars. So the cause is a project setting, not the code.
The likeliest cause: **Root Directory is not `frontend`**. The live site was
probably deployed with the Vercel CLI from inside `frontend/`, which works
without it. Also check that the Production Branch is `main` (it was
`feat/ui-revamp`, now deleted). The deployment's Build Logs tab, which
only the owner can open, shows the exact message.

## After changing settings

1. Deployments > the latest `main` deployment > Redeploy (untick "use
   existing build cache" after changing env vars).
2. Check `https://launchaudit-taupe.vercel.app/api/health` returns
   `{"status":"ok",...}` (proves the proxy reaches the API).
3. Google Cloud console: authorized JavaScript origin
   `https://launchaudit-taupe.vercel.app`, redirect URI
   `https://launchaudit-taupe.vercel.app/api/auth/google/callback`.
