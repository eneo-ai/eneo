# Eneo Production Deployment

Quick deployment reference for Eneo using Docker Compose.

> **First time deploying?** See the [Full Deployment Guide](../DEPLOYMENT.md) for detailed explanations and troubleshooting.

## Files in This Directory

- `docker-compose.yml` - Complete production stack (Traefik, frontend, backend, three ARQ worker roles, tools runtime, PostgreSQL, Redis)
- `docker-compose.web-next.yml` - Optional React/Vite beta served by the existing backend; see [parallel frontend deployment](https://docs.eneo.ai/dev/guides/deployment#run-the-react-beta-alongside-the-existing-app)
- `docker-compose.object-content.yml` - Optional bundled SeaweedFS profile
- `docker-compose.without-tools.yml` - Optional overlay that omits the tools runtime (see [TOOL_RUNTIME.md](TOOL_RUNTIME.md))
- `setup.py` - Generates the missing tools runtime token in `.env`, preserving existing settings
- `.env.template` - Required third-party image digests and optional object-store profile, endpoint, and secret inputs
- `docker-compose.modules.yml` - Optional module overlay (inert unless a `--profile` is passed; see [MODULES.md](MODULES.md))
- `env_backend.template` - Backend configuration (API keys, OIDC, multi-tenancy)
- `env_frontend.template` - Frontend configuration (URLs, OIDC)
- `env_db.template` - Database credentials
- `env_modules.template` / `env_module_ttt.template` - Module configuration (only needed when enabling modules)
- `OBJECT_CONTENT.md` - Offline object-content operations reference
- `TOOL_RUNTIME.md` - Bundled tools runtime operator guide: release bundle, configuration, isolation checklist, upgrade, diagnostics and omitting it (architecture and security model on [docs.eneo.ai](https://docs.eneo.ai/dev/docs/tool-architecture))
- `MCP_APPS.md` - Optional interactive tool views (MCP Apps): the extra hostname, settings and what administrators approve

## Quick Start

Upgrading from 2.3? [Choose Svelte, both apps or React](https://docs.eneo.ai/dev/guides/deployment#choose-web-app) before replacing the Compose file.

```bash
# 1. Copy templates
cp env_backend.template env_backend.env
cp env_frontend.template env_frontend.env
cp env_db.template env_db.env
cp .env.template .env
chmod 600 .env env_backend.env env_frontend.env env_db.env

# 2. Set the three third-party image digest suffixes (Traefik, pgvector, Redis) in .env.
#    Eneo images come from the selected release's release.env (step 7).

# 3. Edit docker-compose.yml (every line to edit is marked "# CHANGE THIS"):
#    - your-email@domain.com (Let's Encrypt email, 1 location)
#    - your-domain.com (your main domain, every occurrence)

# 4. Configure env_db.env:
#    - POSTGRES_PASSWORD=your-secure-password

# 5. Configure env_backend.env:
#    - JWT_SECRET=$(openssl rand -hex 32)
#    - PUBLIC_ORIGIN=https://your-domain.com
#    - Add at least one LLM key: OPENAI_API_KEY or ANTHROPIC_API_KEY
#    - Set initial user credentials (creates login user):
#        DEFAULT_TENANT_NAME=ExampleTenant
#        DEFAULT_USER_EMAIL=user@example.com
#        DEFAULT_USER_PASSWORD=ChangeMePassword1!

# 5b. Optional object storage:
#    - The default deployment uses bounded PostgreSQL-inline content
#    - Follow https://docs.eneo.ai/guides/object-content-storage before enabling it

# 6. Configure env_frontend.env for Svelte and UI rollback:
#    - ENEO_BACKEND_URL=https://your-domain.com
#    - ENEO_BACKEND_SERVER_URL=http://backend:8000
#    - PUBLIC_ENEO_BACKEND_URL=https://your-domain.com
#    - ORIGIN=https://your-domain.com
#    - PUBLIC_ORIGIN=https://your-domain.com

# 7. Download release.env and release.json from the selected Eneo release.
# Generate only the missing runtime token, preserving existing settings.
python3 setup.py
docker network create proxy_tier
docker compose --env-file .env --env-file release.env up -d

# 8. Verify db-init completed successfully (wait ~30 seconds for startup)
docker logs eneo_db_init
# Should see: "Great! Your Tenant and User are all set up."

# 9. Login with DEFAULT_USER_EMAIL / DEFAULT_USER_PASSWORD; Eneo asks for a new password at this first login
```

The default stack does not require a separate object store. Eneo can keep
bounded durable content in PostgreSQL until an administrator explicitly chooses
the bundled SeaweedFS profile or an external compatible endpoint. Each content
record has one byte authority; Eneo never silently copies or falls back between
backends. Use the [Choose Content Storage
guide](https://docs.eneo.ai/guides/object-content-storage) before enabling the
profile or restoring a deployment that already owns object-store content. The
local [operations reference](OBJECT_CONTENT.md) remains available for offline
installations.

## Network Isolation

The stack uses five Docker networks:

| Network | Services | Purpose |
|---|---|---|
| `proxy_tier` (external, created in step 7) | Traefik, frontend, backend, general worker, execution worker, maintenance worker, crawler-worker | Ingress and outbound access (LLM APIs, OIDC, crawling, webhooks) |
| `data_net` (`internal: true`) | db, redis, backend, all workers, db-init | Data layer — no internet egress, unreachable from Traefik/frontend |
| `tool_runtime_net` (`internal: true`) | tool-runtime, backend, general worker, execution worker | Bundled tools runtime; no internet, database, or Redis route (see [TOOL_RUNTIME.md](TOOL_RUNTIME.md)) |
| `object_content_net` (`internal: true`) | optional object-content, backend, general worker, execution worker, crawler-worker | Private S3-compatible byte plane when enabled; no public route |
| `module_net` | Traefik, backend, optional modules | Module traffic — modules reach the backend only (see [MODULES.md](MODULES.md)) |

The backend is the only service on all five networks. PostgreSQL, Redis, and
the optional object-content service are not reachable from the frontend or
Traefik containers and have no outbound internet access.

### Upgrading an existing installation

Installations created from an earlier version of this file had every service on
`proxy_tier`. Choose the Compose invocation that matches the deployment
**before the first recreate**, and keep that same invocation in the deployment
and rollback runbooks. Copy the current `.env.template` to `.env`, set all five
image digest suffixes, and preserve the previous digest set with the deployment
backup.

```bash
# PostgreSQL-inline or an external S3-compatible endpoint:
docker compose up -d
```

If the retained `.env` points to `http://object-content:8333`, the installation
uses Eneo's bundled store. Preserve both its overlay and profile on every
Compose command:

```bash
docker compose \
  --profile object-content \
  -f docker-compose.yml \
  -f docker-compose.object-content.yml \
  config --quiet
docker compose \
  --profile object-content \
  -f docker-compose.yml \
  -f docker-compose.object-content.yml \
  pull
docker compose \
  --profile object-content \
  -f docker-compose.yml \
  -f docker-compose.object-content.yml \
  up -d
```

Containers are recreated with new network membership; the Compose-managed PostgreSQL and Redis volumes are untouched (normally `eneo_eneo_postgres_data` and `eneo_eneo_redis_data` as Docker volumes). Expected downtime is a few seconds.

**Check before upgrading:** anything *outside* this compose file that connected to `db:5432` or `redis:6379` over `proxy_tier` (external backup jobs, admin tools) will lose access. Run such tools with `docker exec` (e.g. `docker exec eneo_db pg_dump ...`) or attach them to `eneo_data_net` explicitly.

**Verify after upgrading:**

```bash
# Should FAIL (frontend can no longer resolve the database):
docker exec eneo_frontend getent hosts db

# Should succeed:
docker exec eneo_backend python -c "import socket; socket.getaddrinfo('db', 5432)"
curl -fsS https://your-domain.com/version

# Required when an object-store endpoint is configured:
curl -fsS https://your-domain.com/api/readyz \
  | jq -e '.detail.object_content.code == "ready"'
```

An HTTP 200 alone is not sufficient for an object-store deployment: it can
also describe the intentionally degraded state in which inline content remains
available. A bundled deployment must additionally show `object-content` in
`docker compose ps`; backend, the general and execution workers, and the store
must share `object_content_net`.

## Troubleshooting

### Can't login with default credentials (401 error)

1. **Check if db-init succeeded:**
   ```bash
   docker logs eneo_db_init
   ```
   You should see `"Great! Your Tenant and User are all set up."`

2. **Check if user exists in database:**
   ```bash
   docker exec -it eneo_db psql -U postgres -d eneo -c "SELECT email, state FROM users;"
   ```

3. **If user doesn't exist**, the db-init likely failed. Reset and try again:
   ```bash
   docker compose down -v
   docker compose up -d
   sleep 30
   docker logs eneo_db_init
   ```

### db-init fails with migration errors

This usually means db-init started before PostgreSQL was ready. The docker-compose.yml includes healthchecks to prevent this, but if you're using a custom configuration, ensure:

- `db` service has a healthcheck
- `db-init` depends on `db` with `condition: service_healthy`

## Full Documentation

**Step-by-Step Guide:** [DEPLOYMENT.md](../DEPLOYMENT.md)

**Multi-Tenancy Setup:** See [Advanced Configuration](../DEPLOYMENT.md#advanced-configuration--features) for per-tenant credentials and federation

## Application release bundle

Frontend, backend, workers and tools runtime use one verified release bundle.
Use the same environment-file arguments for later Compose commands.
Commands that do not show those arguments need them too. To avoid repeating
them, run `export COMPOSE_ENV_FILES=.env,release.env` once in the shell
(Docker Compose 2.24 or later). Keep both
bundle files for rollback; update them together. See [TOOL_RUNTIME.md](TOOL_RUNTIME.md)
for diagnostics, migration from the old overlay, and explicitly omitting tools.
