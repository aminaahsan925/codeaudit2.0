# Deploying LaunchAudit on Azure Container Apps

This guide sets up the backend API on Azure Container Apps, with
persistent storage on Azure Files and the database on Azure Database for
PostgreSQL. The frontend runs on Vercel and forwards `/api/*` to the
backend.

```
browser -> Vercel (Next.js, rewrites /api/*) -> Azure Container Apps ingress -> API (port 8000)
                                                   |-> Azure Files share at /app/artifacts
                                                   |-> Azure Database for PostgreSQL
```

Every command below uses placeholders in angle brackets, such as
`<resource-group>`. Replace them with your own values. Never paste real
secrets into files you commit, into issues, or into chat.

## 0. Before you start

- Install the Azure CLI and sign in: `az login`.
- Add the Container Apps extension:

  ```sh
  az extension add --name containerapp --upgrade
  az provider register --namespace Microsoft.App
  az provider register --namespace Microsoft.OperationalInsights
  ```

- Pick a region and create a resource group:

  ```sh
  az group create --name <resource-group> --location <location>
  ```

## 1. Container registry and the image build workflow

The workflow `.github/workflows/deploy-images.yml` builds the API image
from `backend/Dockerfile` and pushes it to Azure Container Registry with
two tags: the commit SHA and `latest`. The demo shop images get the
commit SHA as well as `v2`.

Create the registry (skip this if you already have one):

```sh
az acr create --resource-group <resource-group> --name <registry-name> --sku Basic
```

The workflow signs in to Azure with OpenID Connect. It needs three
repository **secrets** (Settings > Secrets and variables > Actions >
Secrets):

| Secret | Value |
|---|---|
| `AZURE_CLIENT_ID` | Client ID of the app registration or managed identity that GitHub signs in as |
| `AZURE_TENANT_ID` | Your Microsoft Entra tenant ID |
| `AZURE_SUBSCRIPTION_ID` | The subscription that holds the resource group |

That identity needs a federated credential for this repository and the
`AcrPush` role on the registry, plus `Contributor` on the resource group
if it should roll out new revisions.

The workflow pushes to the registry named in its `ACR_NAME` / `REGISTRY`
env values; change them if you use a different registry.

### Automatic rollout (optional)

Pushing `latest` again does not create a new Container App revision. The
workflow therefore runs `az containerapp update --image
<registry>/launchaudit-api:<commit-sha>` after the build, which does. The
step only runs when both of these repository **variables** are set
(Settings > Secrets and variables > Actions > Variables):

| Variable | Value |
|---|---|
| `AZURE_RESOURCE_GROUP` | `<resource-group>` |
| `AZURE_CONTAINERAPP_NAME` | `<app-name>` |

When either is unset, the step is skipped and the run log notes that the
images were pushed but not rolled out.

## 2. Database: Azure Database for PostgreSQL flexible server

```sh
az postgres flexible-server create \
  --resource-group <resource-group> \
  --name <pg-server> \
  --location <location> \
  --tier Burstable \
  --sku-name Standard_B1ms \
  --storage-size 32 \
  --version 16 \
  --admin-user <pg-admin-user> \
  --admin-password <pg-admin-password> \
  --public-access 0.0.0.0

az postgres flexible-server db create \
  --resource-group <resource-group> \
  --server-name <pg-server> \
  --database-name launchaudit
```

`--public-access 0.0.0.0` allows connections from Azure services only (it
creates the "allow Azure services" firewall rule). For a private setup,
put the server and the Container Apps environment in the same virtual
network instead.

The backend only accepts the `postgresql+psycopg://` scheme in
production. Azure requires TLS, so add `sslmode=require`:

```
postgresql+psycopg://<pg-admin-user>:<url-encoded-password>@<pg-server>.postgres.database.azure.com:5432/launchaudit?sslmode=require
```

URL-encode the password if it contains characters such as `@`, `:`, `/`
or `#`. The container runs `alembic upgrade head` on every start
(`backend/start.sh`), so the empty database gets its tables on the first
boot.

## 3. Container Apps environment

```sh
az containerapp env create \
  --name <environment-name> \
  --resource-group <resource-group> \
  --location <location>
```

## 4. Persistent storage: Azure Files

Uploaded zips (needed to re-run a zip audit) and journey screenshots are
stored under `ARTIFACTS_DIR/<run-id>/`. The container disk is wiped on
every restart and new revision, so mount an Azure Files share there.

Create a storage account and a file share:

```sh
az storage account create \
  --name <storage-account> \
  --resource-group <resource-group> \
  --location <location> \
  --sku Standard_LRS \
  --kind StorageV2 \
  --min-tls-version TLS1_2 \
  --allow-blob-public-access false

az storage share-rm create \
  --resource-group <resource-group> \
  --storage-account <storage-account> \
  --name <file-share> \
  --quota 10 \
  --enabled-protocols SMB
```

Add the share to the Container Apps environment storage. The account key
is read into a shell variable so it never lands in a file:

```sh
STORAGE_KEY=$(az storage account keys list \
  --resource-group <resource-group> \
  --account-name <storage-account> \
  --query "[0].value" --output tsv)

az containerapp env storage set \
  --name <environment-name> \
  --resource-group <resource-group> \
  --storage-name artifacts \
  --azure-file-account-name <storage-account> \
  --azure-file-account-key "$STORAGE_KEY" \
  --azure-file-share-name <file-share> \
  --access-mode ReadWrite

unset STORAGE_KEY
```

The volume is mounted into the app in step 6.

## 5. Create the Container App

Settings that matter:

- **Target port 8000**, external ingress (the API listens on 8000).
- **Min replicas 1, max replicas 1.** Audits run inside the API process
  as background tasks. Scaling to zero kills a running audit, and a
  second replica would not see the other's in-process work. Keep exactly
  one replica until audits move to a separate worker.
- **Memory of at least 2 GiB** (with 1 vCPU): the journey runs headless
  Chromium.

Create the app with its secrets and environment variables. Secrets are
stored as Container Apps secrets and referenced with `secretref:`; their
values never appear in the app's configuration.

```sh
az containerapp create \
  --name <app-name> \
  --resource-group <resource-group> \
  --environment <environment-name> \
  --image <registry-name>.azurecr.io/launchaudit-api:<commit-sha> \
  --registry-server <registry-name>.azurecr.io \
  --registry-identity system \
  --ingress external \
  --target-port 8000 \
  --min-replicas 1 \
  --max-replicas 1 \
  --cpu 1.0 \
  --memory 2.0Gi \
  --secrets \
    database-url="<database-url>" \
    session-secret="<session-secret>" \
    google-client-secret="<google-client-secret>" \
    gemini-api-key="<gemini-api-key>" \
    groq-api-key="<groq-api-key>" \
  --env-vars \
    ENVIRONMENT=production \
    DATABASE_URL=secretref:database-url \
    SESSION_SECRET=secretref:session-secret \
    FRONTEND_URL=https://<vercel-domain> \
    CORS_ORIGINS=https://<vercel-domain> \
    GOOGLE_CLIENT_ID=<google-client-id> \
    GOOGLE_CLIENT_SECRET=secretref:google-client-secret \
    DEMO_LOGIN_ENABLED=false \
    ARTIFACTS_DIR=/app/artifacts \
    GEMINI_API_KEY=secretref:gemini-api-key \
    GROQ_API_KEY=secretref:groq-api-key \
    AUDIT_RATE_LIMIT_PER_HOUR=10 \
    TRUSTED_PROXY_HOPS=2 \
    RUN_TIMEOUT_SECONDS=900 \
    RUN_HEARTBEAT_SECONDS=15 \
    RUN_STALE_AFTER_SECONDS=180
```

`--registry-identity system` turns on the app's system-assigned managed
identity, gives it `AcrPull` on the registry and pulls with it (no
registry password). The CLI creates that role assignment as you, so you
need permission to assign roles on the registry (Owner or User Access
Administrator). Without it, create the app and then run
`az containerapp registry set --name <app-name> --resource-group
<resource-group> --server <registry-name>.azurecr.io --identity system`
as someone who has it, or check the app's Registries and Identity pages
in the portal.

Leave out the secrets and variables for features you do not use (for
example no Google sign-in, or no AI review keys). To change a secret
later:

```sh
az containerapp secret set \
  --name <app-name> \
  --resource-group <resource-group> \
  --secrets session-secret="<new-session-secret>"
```

A secret change takes effect on the next revision; restart the active
revision or run the deploy workflow.

### Environment variables

| Name | Secret? | Purpose |
|---|---|---|
| `ENVIRONMENT` | no | `production`. Required; there is no default. |
| `DATABASE_URL` | yes | `postgresql+psycopg://...` URL from step 2. |
| `SESSION_SECRET` | yes | Signs session tokens. At least 32 random characters. Required in production. Generate with `python -c "import secrets;print(secrets.token_urlsafe(48))"`. |
| `FRONTEND_URL` | no | Public https origin of the Vercel frontend, no path. |
| `CORS_ORIGINS` | no | Comma-separated https origins; must include `FRONTEND_URL`. Never `*`. |
| `GOOGLE_CLIENT_ID` | no | Google sign-in client ID (optional feature). |
| `GOOGLE_CLIENT_SECRET` | yes | Google sign-in client secret. Set together with the client ID. |
| `GOOGLE_REDIRECT_URI` | no | Optional. Defaults to `FRONTEND_URL` + `/api/auth/google/callback`, which reaches the API through the Vercel rewrite. Set it only if Google must call a different URL. |
| `DEMO_LOGIN_ENABLED` | no | `true` to allow demo sign-in in production. Default `false`. |
| `ARTIFACTS_DIR` | no | `/app/artifacts`, the Azure Files mount. (`ARTIFACT_DIR` is the old name and still works.) |
| `GEMINI_API_KEY` | yes | Optional AI review provider key. |
| `GROQ_API_KEY` | yes | Optional AI review provider key. |
| `AUDIT_RATE_LIMIT_PER_HOUR` | no | Audits per hour per user or guest IP. Default 10. |
| `TRUSTED_PROXY_HOPS` | no | `2` for browser -> Vercel -> Azure ingress, so guests are rate-limited by their own IP. Only safe when the ingress accepts traffic from Vercel alone; use `1` if clients can reach the Azure ingress directly. Default 1. |
| `RUN_TIMEOUT_SECONDS` | no | A run longer than this is failed. Default 900. |
| `RUN_HEARTBEAT_SECONDS` | no | How often a running audit reports life. Default 15. |
| `RUN_STALE_AFTER_SECONDS` | no | A run silent this long is failed as stale. Default 180. |
| `SCAN_EXCLUDE_PATTERNS` | no | Comma-separated globs the scanner skips. Unset keeps the defaults (tests, fixtures, examples, vendored and built code). |
| `MAX_REQUEST_BYTES` | no | Request body limit. Default 10485760 (10 MiB). |
| `LOG_LEVEL` | no | Default `INFO`. |

Must stay unset in production: `API_AUTH_TOKEN` (startup fails if set)
and `ALLOW_LOOPBACK_LIVE_CHECKS` (leave false). The container checks the
configuration before migrating and starting (`python -m app.core.config`
in `backend/start.sh`) and lists every bad variable by name, never by
value. Production also requires `CORS_ORIGINS` to include `FRONTEND_URL`,
https origins only.

### Google OAuth client

See `docs/google-signin-setup.md` for creating the client. Google calls
back through the Vercel proxy, not the Azure URL. On the OAuth client:

- **Authorized JavaScript origins**: `https://<vercel-domain>`
- **Authorized redirect URIs**: `https://<vercel-domain>/api/auth/google/callback`

Leave `GOOGLE_REDIRECT_URI` unset (it defaults to `FRONTEND_URL` +
`/api/auth/google/callback`), or set it to exactly that URL.

## 6. Mount the Azure Files volume at /app/artifacts

Volume mounts are set through the app's YAML. Export it:

```sh
az containerapp show \
  --name <app-name> \
  --resource-group <resource-group> \
  --output yaml > app.yaml
```

Edit `app.yaml`. Under `properties.template`, add the volume, and add the
mount to the API container (keep everything else as it is):

```yaml
properties:
  template:
    containers:
      - name: <app-name>
        # ...image, env, resources unchanged...
        volumeMounts:
          - volumeName: artifacts
            mountPath: /app/artifacts
    volumes:
      - name: artifacts
        storageName: artifacts
        storageType: AzureFile
        # One comma-separated string. The image runs as uid/gid 10001,
        # not root; without uid/gid the SMB share mounts as root and the
        # app cannot write to it.
        mountOptions: "uid=10001,gid=10001,dir_mode=0750,file_mode=0640"
```

`mountOptions` is supported for `AzureFile` (SMB) volumes on Container
Apps. If your CLI or API version drops it on update, set the same mount
options on the volume in the portal (Container App > Volumes) and check
that the app can write: a failed write shows up in the logs as a
permission error when the first zip is uploaded.

Apply it, then delete the local file (it describes your app):

```sh
az containerapp update \
  --name <app-name> \
  --resource-group <resource-group> \
  --yaml app.yaml

rm app.yaml
```

Make sure `ARTIFACTS_DIR=/app/artifacts` is set (step 5). Run folders are
created on demand. If a screenshot or upload is gone (an old run, or a
share that was emptied), the API answers 404 with
`{"error": {"code": "artifact_missing", "message": "This screenshot is no
longer available."}}`, and a zip re-run fails with a clear message
instead of scanning nothing.

## 7. Health check and first deploy

The API answers `GET /api/health`. Check it after the first revision is
running:

```sh
az containerapp show \
  --name <app-name> \
  --resource-group <resource-group> \
  --query properties.configuration.ingress.fqdn --output tsv

curl https://<app-fqdn>/api/health
```

From then on, every push to the deploy branch builds images tagged with
the commit SHA and, when the repository variables from step 1 are set,
rolls the app to that image as a new revision.

## 8. Frontend on Vercel: proxying /api/*

The browser never calls the Azure URL directly. `frontend/next.config.ts`
rewrites every `/api/:path*` request to `${BACKEND_URL}/api/:path*`, so
cookies, screenshots and PDFs stay on the frontend's own origin.

In the Vercel project (Settings > Environment Variables), set:

| Name | Value |
|---|---|
| `BACKEND_URL` | `https://<app-fqdn>` (the Container App URL, no trailing slash, no `/api`) |

`BACKEND_URL` is server-only: never give it a `NEXT_PUBLIC_` prefix.
Redeploy the frontend after changing it, because rewrites are fixed at
build time.

Then set `FRONTEND_URL` and `CORS_ORIGINS` on the Container App to the
Vercel production domain (step 5), so redirects and CORS match.
`NEXT_PUBLIC_API_BASE_URL` is no longer read; remove it from Vercel if
it is still set.

### Restricting the Azure ingress

`TRUSTED_PROXY_HOPS=2` trusts the second-from-right `X-Forwarded-For`
entry, which only Vercel sets. A client that calls the Azure URL directly
controls that entry and can pick its own guest rate-limit key. If your
Vercel plan gives fixed egress IPs, allow only those with
`az containerapp ingress access-restriction set --action Allow
--ip-address <cidr> --rule-name vercel ...` (check the current rule
options in the portal under Ingress > IP restrictions). Without fixed IPs,
accept the risk or set `TRUSTED_PROXY_HOPS=1`, which rate-limits guests
per Vercel egress IP instead.

## Checklist

- [ ] Image tagged with the commit SHA is running (`az containerapp show ... --query properties.template.containers[0].image`).
- [ ] Min and max replicas are both 1; memory is at least 2 GiB.
- [ ] Azure Files share mounted at `/app/artifacts` and `ARTIFACTS_DIR=/app/artifacts`.
- [ ] `DATABASE_URL` points at the flexible server with `postgresql+psycopg://` and `sslmode=require`.
- [ ] All secret values are Container Apps secrets referenced with `secretref:`.
- [ ] Vercel `BACKEND_URL` points at the Container App, and `/api/health` answers through the frontend domain.
- [ ] `FRONTEND_URL` is the Vercel https origin and `CORS_ORIGINS` includes it.
- [ ] Google client: JavaScript origin `https://<vercel-domain>`, redirect URI `https://<vercel-domain>/api/auth/google/callback`.
- [ ] `API_AUTH_TOKEN` is unset; `DEMO_LOGIN_ENABLED` is `true` only if you want demo sign-in.
- [ ] `TRUSTED_PROXY_HOPS` matches how traffic reaches the API (2 behind Vercel, ingress restricted).
