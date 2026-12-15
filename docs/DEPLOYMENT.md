# Eneo Production Deployment (Docker Compose)

This guide provides a streamlined, step-by-step process to deploy Eneo in a production environment on a single Linux host using Docker Compose.

> **Note**: For local development, please see the [INSTALLATION.md](./INSTALLATION.md) guide.

> **Quick Reference Available:** Already familiar with the process? Use the [Quick Reference Guide](./deployment/README.md) for condensed commands.

## 📁 Required Files Location

All deployment files (`docker-compose.yml` and environment templates) are located in the [`docs/deployment/`](https://github.com/eneo-ai/eneo/tree/develop/docs/deployment) folder:

```bash
# Clone the repository and navigate to deployment folder
git clone https://github.com/eneo-ai/eneo.git
cd eneo/docs/deployment/

# You'll find these files:
# - docker-compose.yml
# - .env.template
# - env_backend.template
# - env_frontend.template
# - env_db.template
```

## 📋 Prerequisites

Before you begin, ensure you have the following:

- **Linux server** with Docker and the Docker Compose plugin installed
- **Domain name** (e.g., `eneo.your-company.com`) with its DNS A record pointing to your server's public IP address
- **Email address** for notifications from Let's Encrypt regarding your SSL certificate
- **At least one AI provider API key** (e.g., OpenAI, Anthropic, Google Gemini)
- **Server firewall** configured to allow inbound traffic on ports 80 (HTTP) and 443 (HTTPS)

## 🔒 Security Checklist

Review this checklist before you begin deployment. Ensure your setup meets these security requirements:

- [ ] Domain and email are correctly set in `docker-compose.yml`
- [ ] The three third-party image digest suffixes are set in `.env`, and the selected release's `release.env` is downloaded
- [ ] A strong, unique password will be generated for `POSTGRES_PASSWORD`
- [ ] Strong, unique secrets will be generated for `JWT_SECRET` and `URL_SIGNING_KEY`
- [ ] You will change the default user password immediately after first login
- [ ] Your server's firewall only exposes ports 80 and 443 to the internet

> **Important**: Complete all items in this checklist during the deployment process. Skipping security steps puts your deployment at risk.

## 🐳 The Docker Compose Setup

The provided `docker-compose.yml` file defines all the services needed to run Eneo as a complete, ready-to-use stack:

- **`traefik`**: A reverse proxy that handles incoming traffic, routes it to the correct service, and automatically manages SSL certificates
- **`frontend`**: The web interface for Eneo
- **`backend`**: The main API and application logic
- **`tool-runtime`**: Isolated execution for bundled tools, enabled by administrators
- **`worker`**: The general ARQ worker for document ingestion, integrations, and audit jobs
- **`crawler-worker`**: The dedicated ARQ worker for website crawls on the isolated crawler queue
- **`task-execution-worker`**: The ARQ worker that executes Flow runs on the dedicated execution-capacity queue
- **`task-maintenance-worker`**: The ARQ worker and scheduler for Flow recovery, review expiry, and audit/webhook outboxes
- **`db`**: A PostgreSQL database with the pgvector extension for storing all application data
- **`redis`**: An in-memory data store used for caching and managing background jobs

### A Note on Flexibility

> This `docker-compose.yml` file with Traefik is a convenient, all-in-one solution, but it is **not mandatory**.
>
> The Eneo frontend and backend images are self-contained and can be run in any container environment. You can integrate them into your own custom `docker-compose.yml` file or deploy them using other tools like Nginx, Caddy, or cloud-based load balancers if you prefer.
> Custom deployments must run all three worker roles. The general worker does
> not consume jobs from the platform execution or maintenance queues.

## 🚀 Deployment in 4 Steps

Follow these steps to get your Eneo instance up and running.

### Step 1: Prepare Configuration Files

First, copy the provided template files to create your local environment configuration.

```bash
cp env_backend.template env_backend.env
cp env_frontend.template env_frontend.env
cp env_db.template env_db.env
cp .env.template .env
chmod 600 .env env_backend.env env_frontend.env env_db.env
python3 setup.py
```

Download the selected release's completed `release.env` and `release.json` alongside these files. Use `--env-file .env --env-file release.env` with Compose commands.

### Step 2: Configure Your Environment

This is the most critical step. You will set the required variables for your specific setup.

#### A. Immutable Images in `.env`

Docker Compose rejects missing or empty third-party image digests. Set these
three values in `.env`, using only the 64-character hexadecimal suffix after
`sha256:`:

```dotenv
TRAEFIK_IMAGE_DIGEST=
PGVECTOR_IMAGE_DIGEST=
REDIS_IMAGE_DIGEST=
```

Use organization-approved Traefik, pgvector, and Redis release digests. The Eneo
application images come from the release bundle's `release.env`, which pins them
by digest. Keep both with each deployment backup.

#### B. Domain & SSL in `docker-compose.yml`

You need to tell Traefik (our reverse proxy) which domain to use and what email to use for SSL certificate registration.

Open `docker-compose.yml` and replace the following placeholders:
- **`your-email@domain.com`**: Replace with your actual email address
- **`your-domain.com`**: Replace in all four locations with your actual domain name

<details>
<summary>💡 Click for an example using sed</summary>

```bash
# Replace with your email for Let's Encrypt notifications
sed -i 's/your-email@domain.com/ops@your-company.com/g' docker-compose.yml

# Replace with your domain name for Traefik routing rules
sed -i 's/your-domain.com/eneo.your-company.com/g' docker-compose.yml
```

</details>

#### C. Database Password in `env_db.env`

Generate a secure password for your PostgreSQL database.

```bash
# This command generates a strong password and appends it to the file
echo "POSTGRES_PASSWORD=$(openssl rand -base64 32)" >> env_db.env
```

#### D. Backend Secrets & API Keys in `env_backend.env`

Configure the backend with security secrets and your chosen AI provider's API key.

```bash
# 1. Add at least ONE AI provider key (example for OpenAI)
echo "OPENAI_API_KEY=sk-proj-xxxxxxxxxxxxxxxxxxxxxxxx" >> env_backend.env

# 2. Generate and add required security secrets
echo "JWT_SECRET=$(openssl rand -hex 32)" >> env_backend.env
echo "URL_SIGNING_KEY=$(openssl rand -hex 32)" >> env_backend.env
```

#### E. Frontend Configuration in `env_frontend.env`

The frontend needs three URLs configured and must share the exact same `JWT_SECRET` as the backend.

```bash
# 1. Set the URLs (replace eneo.your-company.com with your actual domain)
# Server-side URL - used by frontend SSR
echo "ENEO_BACKEND_URL=https://eneo.your-company.com" >> env_frontend.env

# Internal URL - server-to-server within Docker (skips Traefik, faster)
echo "ENEO_BACKEND_SERVER_URL=http://backend:8000" >> env_frontend.env

# Client-side URL - used by browser for API calls (PUBLIC_ exposes to browser)
echo "PUBLIC_ENEO_BACKEND_URL=https://eneo.your-company.com" >> env_frontend.env

# Origin - used for cookies and CORS
echo "ORIGIN=https://eneo.your-company.com" >> env_frontend.env

# Public origin - required for OIDC authentication
echo "PUBLIC_ORIGIN=https://eneo.your-company.com" >> env_frontend.env

# 2. Copy the JWT_SECRET from the backend's .env file
JWT_SECRET_VALUE=$(grep '^JWT_SECRET=' env_backend.env | cut -d= -f2-)
echo "JWT_SECRET=$JWT_SECRET_VALUE" >> env_frontend.env
```

> **Important**:
> - The `JWT_SECRET` must be identical in both `env_backend.env` and `env_frontend.env` for authentication to work correctly.
> - `ENEO_BACKEND_SERVER_URL` must be `http://backend:8000` (using Docker service name, not `localhost`).
> - `PUBLIC_ENEO_BACKEND_URL` is the URL the browser uses - must be your public domain.
> - `PUBLIC_ORIGIN` is required for OIDC authentication.

### Step 3: Launch the Application

With the configuration complete, you can now start all the services.

```bash
# Create the external network required by Traefik
docker network create proxy_tier

# Start all services in the background
docker compose --env-file .env --env-file release.env up -d
```

> **Note on networks**: `proxy_tier` is the only network you create manually. The compose file also defines managed networks including `tool_runtime_net` (private tools runtime access), `data_net` (internal — PostgreSQL and Redis are isolated from the internet and from Traefik/frontend) and `module_net` (used by optional module containers). See the [network isolation section](deployment/README.md#network-isolation) for details, and [MODULES.md](deployment/MODULES.md) for enabling optional modules.

The initial startup may take a few minutes as Docker downloads the necessary container images. Once done, you can visit `https://your-domain.com` in your browser.

### Step 4: First-Time Login (Critical Security Step)

After deployment, you **must** secure the default account.

1. Log in with the default credentials:
   - **Email**: `user@example.com`
   - **Password**: `ChangeMePassword1!`

2. **Immediately** open **Account** from the user menu, then change your password under **Password**.

**Congratulations!** Your Eneo instance is now deployed and secured. 🎉

## ⚙️ Managing Your Instance

Here are some common commands for operating your Eneo deployment.

**Check the status of all services:**
```bash
docker compose ps
```

**View logs for a specific service (e.g., backend):**
```bash
docker compose logs -f backend
```

**Update using a completed application release bundle:**
Download the selected release's `release.env` and `release.json`, then run:
```bash
docker compose --env-file .env --env-file release.env pull
docker compose --env-file .env --env-file release.env up -d
```

Use those environment-file arguments for all Compose commands below when deploying a bundle, including the ones that do not show them. To avoid repeating them, run `export COMPOSE_ENV_FILES=.env,release.env` once in the shell (Docker Compose 2.24 or later).

**Stop and remove all containers:**
```bash
docker compose down
# Note: This does not delete your data volumes (database, etc.)
# To remove data as well, use: docker compose down --volumes
```

### Docker Volumes

Eneo uses several Docker volumes for persistent data storage:

| Docker volume | Path | Description |
|---------------|------|-------------|
| `eneo_eneo_postgres_data` | `/var/lib/postgresql/data` | PostgreSQL database storage |
| `eneo_eneo_redis_data` | `/data` | Redis cache and job queue state |
| `eneo_eneo_backend_data` | `/app/data` | Backend application data |
| `eneo_eneo_temp_files` | `/tmp` | Temporary files and audit log exports (auto-cleaned after 24h) |
| `eneo_traefik_letsencrypt` | `/letsencrypt` | SSL certificates |

> **Note**: Docker volume names include the fixed Compose project prefix from `name: eneo`. The corresponding Compose volume keys in `docker-compose.yml` omit the first `eneo_` prefix.

## 🔄 Upgrading Your Eneo Instance

### Production Requirement: Pinned Images

Frontend, backend, and tools runtime share one version and source revision. Use the
completed bundle from [GitHub Releases](https://github.com/eneo-ai/eneo/releases):
`release.json` records the revision and immutable image digests, and `release.env`
applies them to every application service, including workers and initialization.

For source examples, set one `ENEO_VERSION` (for example `2.3.0` for Git tag
`v2.3.0`). No application image defaults to `latest`. Run `python3 setup.py`
once to create a protected runtime token if absent; it preserves existing settings.

Registry aliases change sequentially. External deployment systems must wait for the
completed bundle and deploy all its images together. Keep the previous bundle for
rollback, subject to the release's database compatibility guidance.

The runtime is included automatically. Administrators still activate capabilities
in Admin → Tools. See [Tools runtime](deployment/TOOL_RUNTIME.md) for migration
from the old overlay, diagnostics, and deployments that omit the runtime.

Traefik, pgvector, and Redis are third-party images: set their three digest
suffixes in `.env`. Compose builds each identity as
`repository@sha256:<digest-suffix>` and rejects an unset value. Use approved
release artifacts and keep the previous set with the matching backup.

### Before You Upgrade

> **⚠️ IMPORTANT:** Always back up your data before upgrading to a new version.

```bash
# Back up your database
docker compose exec db pg_dump -U postgres eneo > backup_$(date +%Y%m%d).sql

# Back up your volumes
docker compose down
docker run --rm -v eneo_eneo_postgres_data:/data -v $(pwd):/backup ubuntu tar czf /backup/postgres_data_backup.tar.gz /data
```

### Upgrading Between Minor Versions

Download the next completed bundle, preserve the previous bundle, and apply it:

```bash
docker compose --env-file .env --env-file release.env pull
docker compose --env-file .env --env-file release.env up -d
```

Check service health and Admin → Tools after deployment. To roll back, apply the
previous complete bundle with the same commands, after checking database compatibility.

### Upgrading Between Major Versions or After Long Gaps

If upgrading from a very old image or across major versions (e.g., develop branch to release branch), you may encounter database migration issues.

**Symptoms:**
- "Unauthorized" errors in the frontend after upgrade
- Backend fails to start with database errors
- User authentication no longer works

**Resolution:**

The safest approach is to start fresh:

```bash
# 1. Back up your data (if needed)
docker compose exec db pg_dump -U postgres eneo > backup.sql

# 2. Stop all containers
docker compose down

# 3. Remove volumes (ensures clean state)
docker volume rm eneo_eneo_postgres_data eneo_eneo_redis_data eneo_eneo_backend_data
# Verify volumes are removed: docker volume ls

# 4. Start with fresh installation
docker compose --env-file .env --env-file release.env up -d

# 5. Restore data if needed (advanced)
# docker compose exec -T db psql -U postgres eneo < backup.sql
```

> **Note:** If you need to preserve your data across major migrations, use `pg_dump` to export, then restore to the fresh database. This may require manual schema adjustments depending on the changes between versions.

## ✨ Advanced Configuration & Features

Enable optional features by setting variables in `env_backend.env`.

### Observability & Logging

Eneo writes structured logs as NDJSON to STDOUT and emits distributed traces using the OpenTelemetry SDK. There is no built-in log shipper or trace exporter; the choice of log collector and aggregation system is left to your infrastructure.

Minimum production setup in `env_backend.env`:

```bash
JSON_LOGS=true
OTEL_SERVICE_NAME=eneo
OTEL_SERVICE_VERSION=<your-git-sha-or-release-tag>
OTEL_DEPLOYMENT_ENVIRONMENT=production
```

For the full log schema, ID contract (`trace_id`, `error_id`, `correlation_id`), redaction policy, and a Kubernetes log-collection reference setup with Fluent Bit and Vector, see [OBSERVABILITY.md](./OBSERVABILITY.md).


**Enable Crawler & Document Upload:**
> To use the web crawler or upload documents, the worker service must be running and at least one embedding model must be enabled in the admin panel.

**Access Sysadmin Endpoints:**
To get access to system administration endpoints, set an API key:
```bash
ENEO_SUPER_API_KEY=your-secure-api-key
```

**Configure Modules:**
Use **Admin > Modules** while signed in with the `modules` permission. Eneo
derives the organization from the session; no separate module-management
environment key or tenant ID is required.

### Multi-Tenant Features

Eneo supports advanced multi-tenancy for organizations hosting multiple municipalities or departments:

**Per-Tenant LLM Credentials:**

Enable tenant-specific API keys for isolated billing and compliance:

```bash
# 1. Generate encryption key (required for credential security)
cd backend
docker compose exec backend uv run python -m eneo.cli.generate_encryption_key

# 2. Add to env_backend.env
ENCRYPTION_KEY=<generated-44-char-key>
TENANT_CREDENTIALS_ENABLED=true

# 3. Configure per-tenant credentials via API
curl -X PUT https://your-domain.com/api/v1/sysadmin/tenants/{tenant_id}/credentials/openai \
  -H "X-API-Key: ${ENEO_SUPER_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"api_key": "sk-proj-tenant-specific-key"}'
```

**Per-Tenant Identity Providers:**

Allow each tenant to use their own IdP (Entra ID, Auth0, Okta, etc.):

```bash
# 1. Enable federation mode in env_backend.env
FEDERATION_ENABLED=true
ENCRYPTION_KEY=<same-key-as-above>

# 2. Configure per-tenant IdP via API
curl -X PUT https://your-domain.com/api/v1/sysadmin/tenants/{tenant_id}/federation \
  -H "X-API-Key: ${ENEO_SUPER_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "entra_id",
    "discovery_endpoint": "https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration",
    "client_id": "...",
    "client_secret": "...",
    "allowed_domains": ["municipality.gov"]
  }'
```

To update the current federation later without resending the full payload, use `PATCH` instead of `PUT`:

```bash
curl -X PATCH https://your-domain.com/api/v1/sysadmin/tenants/{tenant_id}/federation \
  -H "X-API-Key: ${ENEO_SUPER_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"allowed_domains": ["municipality.gov", "municipality.se"]}'
```

**⚠️ Important Notes:**
- Backup your `ENCRYPTION_KEY` securely - lost keys make encrypted data unrecoverable
- In strict mode (`TENANT_CREDENTIALS_ENABLED=true`), tenants without configured credentials cannot use LLM features
- Federation requires each tenant to have a unique `slug` - run `uv run python -m eneo.cli.backfill_tenant_slugs` if needed

**Documentation:**
- [Federation Per Tenant](./FEDERATION_PER_TENANT.md) - Architecture and setup
- [AI Providers](https://docs.eneo.ai/guides/ai-providers) - Provider configuration & credential management
- [Multi-Tenant OIDC Setup](./MULTITENANT_OIDC_SETUP_GUIDE.md) - Step-by-step guide

## 🔧 Troubleshooting

If you encounter issues, here are some common problems and their solutions.

### SSL Certificate Not Issued (HTTPS not working)
- Confirm your domain's DNS A record correctly points to the server's IP
- Check the Traefik logs for errors from Let's Encrypt:
  ```bash
  docker compose logs -f traefik
  ```

### "Unauthorized" or General Login Errors

**First, check JWT configuration:**
- Ensure the `JWT_SECRET` is exactly the same in both `env_backend.env` and `env_frontend.env`

**If upgrading from an old version:**
- Database migration issues can cause authentication failures
- See the [Upgrading Your Eneo Instance](#upgrading-your-eneo-instance) section for guidance on starting fresh

### Default User Not Created (Can't Login)
If the database tables exist but you can't login with `user@example.com` / `ChangeMePassword1!`:
- Check that the `DEFAULT_*` variables are set (not commented out) in `env_backend.env`:
  ```bash
  DEFAULT_TENANT_NAME=ExampleTenant
  DEFAULT_TENANT_QUOTA_LIMIT=10737418240
  DEFAULT_USER_NAME=ExampleUser
  DEFAULT_USER_EMAIL=user@example.com
  DEFAULT_USER_PASSWORD=ChangeMePassword1!
  ```
- Re-run the database initialization:
  ```bash
  docker compose run --rm db-init
  ```

### Frontend Shows "ECONNREFUSED 127.0.0.1:8000"
This means the frontend is trying to connect to `localhost` instead of the backend container:
- Check `env_frontend.env` has the correct URLs:
  ```bash
  ENEO_BACKEND_URL=https://your-domain.com        # Public URL (your actual domain)
  ENEO_BACKEND_SERVER_URL=http://backend:8000     # Must be "backend", NOT "localhost"
  ORIGIN=https://your-domain.com
  ```
- In Docker, `localhost` means "this container" - use `backend` (the Docker service name) instead

### HTTP to HTTPS Redirect Not Working
If you see `middleware "redirect-to-https@docker" does not exist` in Traefik logs:
- Ensure the `traefik` service in `docker-compose.yml` has `traefik.enable=true` in its labels:
  ```yaml
  traefik:
    labels:
      - "traefik.enable=true"  # This line is required!
      - "traefik.http.middlewares.redirect-to-https.redirectscheme.scheme=https"
      - "traefik.http.middlewares.redirect-to-https.redirectscheme.permanent=true"
  ```

### 502 Bad Gateway or 404 Not Found
- Verify that you replaced `your-domain.com` in all four places within `docker-compose.yml`
- Check the backend and frontend logs for startup errors:
  ```bash
  docker compose logs -f backend
  docker compose logs -f frontend
  ```

### Cannot click "Users" in Admin Panel
- Ensure user access management is enabled in `env_backend.env`:
  ```bash
  USING_ACCESS_MANAGEMENT=True
  ```

### Cannot create "Apps"
- This feature often relies on a transcription model
- Go to the admin panel, navigate to the "Models" page, select the "Transcription" tab, and enable a model like Whisper

### Errors when uploading large files (e.g., PDFs)
- Ask an administrator with the Storage permission to review configured and
  effective limits in **Admin > File storage**. Policy updates apply without
  restarting backend or worker.
- For PostgreSQL-inline session uploads, the effective limit is the smaller of
  the admin policy and the operator-owned
  PostgreSQL inline storage capacity.
- For object-store session uploads, the effective limit is the smaller of the
  admin policy and the portable multipart envelope derived from deployment
  transport settings.
- FastAPI/Starlette multipart parsing happens before route admission and may
  use temporary disk. Eneo's admission check rejects an oversized File or Icon
  before its own capture/spool or any storage mutation. Use
  ingress/request-body limits and configure and monitor temporary-disk capacity
  to protect that earlier parsing boundary.

### Large documents are rejected or slow to process
Text is extracted from every uploaded document (chat attachments, knowledge
uploads and crawled files) in a short-lived child process with CPU, memory,
time and output limits, set by the `FILE_EXTRACTION_*` variables in
`env_backend.env`. A document that exceeds a limit is rejected with an
extraction-limit error; the backend and the workers keep running.

- **"exceeded the PDF page limit"**: the PDF has more pages than
  `FILE_EXTRACTION_MAX_PDF_PAGES` (default 1,000).
- **"exceeded the document resource limit"**: the extracted text is larger than
  `FILE_EXTRACTION_MAX_OUTPUT_BYTES` (default 10 MB), or the parser ran out of
  `FILE_EXTRACTION_CPU_SECONDS` or `FILE_EXTRACTION_MEMORY_BYTES`. Large
  spreadsheets usually hit the output limit first. A PDF that runs out of CPU
  or memory is read once more from its text layer, without table detection,
  and is rejected only if that reading fails too.
- **"exceeded the extraction deadline"**: parsing took longer than
  `FILE_EXTRACTION_TIMEOUT_SECONDS`.

PDFs up to `FILE_EXTRACTION_PDF_LAYOUT_MAX_PAGES` (default 200) get table
detection, which is slow (tens of milliseconds of CPU per page). Longer PDFs
are read from their text layer instead: a 700-page report takes one to two
seconds and well under 200 MB of memory, but tables come out as plain lines
of text.

Table detection costs CPU and memory per object on a page, not per page. A
drawing or a plan can hold tens of thousands of lines and take ten seconds on
its own. A page with more than `FILE_EXTRACTION_PDF_LAYOUT_MAX_PAGE_OBJECTS`
objects (default 5,000) is therefore read from its text layer, while the other
pages of the same PDF keep their table detection.

To accept very long PDFs, for example 10,000 pages:

1. Raise `FILE_EXTRACTION_MAX_PDF_PAGES`.
2. Raise `FILE_EXTRACTION_MAX_OUTPUT_BYTES`. A dense text page is about 2 to
   2.5 KB of text, so 10,000 pages need roughly 25 MB.
3. Raise the upload size limits in **Admin > File storage** and at the ingress.
   A text PDF of that length is typically well over 100 MB.
4. Restart the backend and the workers.

The default CPU, memory and time limits do not need to change for this. Keep
in mind that a document of that size is far larger than any model context:
add it to a knowledge collection, where it is chunked and searched, instead
of attaching it to a chat.

A `502 Bad Gateway` on a large upload usually means a backend process was
killed while handling it. Check the backend log for `WORKER TIMEOUT` (the event loop was
blocked longer than the gunicorn timeout) and the host for out-of-memory
kills.
