# Troubleshooting Guide

This guide covers common issues encountered when setting up, deploying, or using Eneo, along with their solutions.

When you deploy a release bundle, add `--env-file .env --env-file release.env` to
the `docker compose` commands below. To avoid repeating them, run
`export COMPOSE_ENV_FILES=.env,release.env` once in the shell (Docker Compose
2.24 or later).

---

## 🔍 Quick Diagnosis

### System Health Checks

Run these commands to quickly assess system status:

```bash
# Check all services
docker compose ps

# Check service logs
docker compose logs --tail=50

# Check system resources
docker stats --no-stream
df -h

# Test network connectivity
curl -I http://localhost:3101  # React development server
curl -I http://localhost:8123/version  # Backend (development)
```

#### Health Check Endpoints

Eneo provides dedicated health check endpoints for monitoring:

```bash
# Backend API health (includes worker status)
curl http://localhost:8123/api/healthz

# Svelte web health (when running Svelte)
curl http://localhost:3000/healthz

# Check HTTP status codes
curl -w "%{http_code}" -s -o /dev/null http://localhost:8123/api/healthz
```

**Backend Health Response**:

The answer below is shortened. It also tells how the file storage
(`object_content`) and each retention task (`retention`) stand.

*Healthy System (HTTP 200)*:
```json
{
  "detail": {
    "status": "HEALTHY",
    "timestamp": "2025-01-20T10:30:45.123456+00:00",
    "backend": {
      "status": "HEALTHY",
      "last_heartbeat": "2025-01-20T10:30:45.123456+00:00",
      "details": "Backend API server operational"
    },
    "worker": {
      "status": "HEALTHY",
      "last_heartbeat": "2025-01-20T10:30:45.123456+00:00",
      "details": "Worker statistics and status"
    }
  }
}
```

*Unhealthy System (HTTP 503)*. This one has the format of the API's errors, with
the report in `details`. For now, `detail` repeats it:
```json
{
  "message": "Something went wrong.",
  "details": {
    "status": "UNHEALTHY",
    "timestamp": "2025-01-20T10:30:45.123456+00:00",
    "backend": {
      "status": "HEALTHY",
      "last_heartbeat": "2025-01-20T10:30:45.123456+00:00",
      "details": "Backend API server operational"
    },
    "worker": {
      "status": "UNHEALTHY",
      "last_heartbeat": null,
      "details": "Worker health check key not found or expired"
    }
  }
}
```

**Frontend Health Response**:
```json
{
  "status": "OK",
  "timestamp": "2025-01-20T10:30:45.123456+00:00",
  "service": "frontend-web"
}
```

**HTTP Status Codes**:
- `200 OK`: The system works. The status is `DEGRADED` when the file storage or a retention task needs attention
- `503 Service Unavailable`: The worker, Redis or the file storage is down

**Worker Status Meanings**:
- `HEALTHY`: ARQ worker is running and processing jobs
- `UNHEALTHY`: Worker health check key expired (worker down)
- `UNKNOWN`: Redis connection error or worker status unclear

---

## 🚀 Installation & Setup Issues

### Browser calls from another origin are refused with `disallowed_cors_origin`

The backend accepts a request that carries an `Origin` header only when that
origin is registered in the `allowed_origins` table (or is the API's own
origin, or the request authenticates with an active secret API key). A page on
`localhost`, `127.0.0.1` or `[::1]` passes without an entry only with
`ENVIRONMENT=development`; elsewhere register it, for example
`http://localhost:*` for any port. Anything else is answered with `400` and the
code `disallowed_cors_origin` before routing, so the backend log shows no
attempt for the endpoint and the response has no trace id.

Up to Eneo 2.2 the web app's own server-side calls carried the browser
`Origin` as well, so an unregistered public URL also broke username/password
login with a generic "invalid credentials" error. From 2.3.0 those calls send
no `Origin` when `ENEO_BACKEND_URL` is the app's own origin (the standard
single-host setup) and do not depend on the allowlist there. A backend served
from another origin still needs the app origin registered, as the browser
needs it too; the web app log then names the backend code
(`Code: disallowed_cors_origin`) and shows the user that the service could not
be reached rather than that the password was wrong.

1. **Check the backend log** – every refused request is logged as
   `CORS origin refused: <method> <path> from origin <origin>`. On startup,
   `init_db.py` registers `PUBLIC_ORIGIN` for the default tenant and prints
   `Note! PUBLIC_ORIGIN not set or invalid. Skipping allowed_origins seed.`
   or `No tenants found; skipping allowed_origins seed.` when it could not.

2. **Verify environment configuration** – `PUBLIC_ORIGIN` in the backend
   `.env` must be the externally reachable `https://` URL without a path, the
   same value as the frontend's `ORIGIN`.

3. **Inspect the allowlist manually**:

   ```bash
   docker compose exec db \
     psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
     -c 'SELECT url, tenant_id FROM allowed_origins;'
   ```

4. **Backfill manually (optional)** – re-run `python init_db.py` with the
   variable set (idempotent), or insert the URL explicitly:

   ```sql
   INSERT INTO allowed_origins (url, tenant_id)
   VALUES ('https://your-domain.com', '<tenant-uuid>')
   ON CONFLICT (tenant_id, url) DO NOTHING;
   ```

   Replace `<tenant-uuid>` with the ID from `SELECT id FROM tenants;`.

### DevContainer Problems

<details>
<summary>🐳 "Reopen in Container" option not appearing</summary>

**Problem**: VS Code doesn't show the container prompt.

**Solutions**:
1. **Install Dev Containers extension**:
   - Open VS Code Extensions (Ctrl+Shift+X)
   - Search for "Dev Containers" by Microsoft
   - Install the extension

2. **Manual container opening**:
   ```bash
   # In VS Code, press Ctrl+Shift+P
   # Type: "Dev Containers: Reopen in Container"
   # Select the option
   ```

3. **Check .devcontainer configuration**:
   ```bash
   # Verify .devcontainer/devcontainer.json exists
   ls -la .devcontainer/
   ```

**Prevention**: Always install Dev Containers extension before opening the project.

</details>

<details>
<summary>🐳 Container build fails or takes too long</summary>

**Problem**: DevContainer fails to build or takes excessive time.

**Solutions**:
1. **Increase Docker resources**:
   - Open Docker Desktop
   - Go to Settings → Resources
   - Increase Memory to 4GB+ and CPU to 2+ cores
   - Apply & Restart

2. **Clear Docker cache**:
   ```bash
   docker system prune -a
   docker builder prune -a
   ```

3. **Rebuild container**:
   ```bash
   # In VS Code: Ctrl+Shift+P
   # Type: "Dev Containers: Rebuild Container"
   ```

4. **Check Docker Desktop status**:
   - Ensure Docker Desktop is running
   - Check for Docker updates

**Prevention**: Allocate sufficient Docker resources before starting.

</details>

<details>
<summary>🐍 Python/uv dependency issues</summary>

**Problem**: uv installation fails or dependencies conflict.

**Solutions**:
1. **Clear uv cache and reinstall**:
   ```bash
   uv cache clean
   uv sync
   ```

2. **Python version check**:
   ```bash
   # Check Python version
   python3 --version  # Should be 3.11.5 or a later 3.11 release

   # uv uses system Python - ensure correct version is installed
   ```

3. **Lock file issues**:
   ```bash
   # Delete lock file and regenerate
   rm uv.lock
   uv sync
   ```

**Prevention**: Use the provided DevContainer for consistent environment.

</details>

<details>
<summary>📦 Node.js/bun dependency issues</summary>

**Problem**: bun installation fails or packages conflict.

**Solutions**:
1. **Update bun**:
   ```bash
   npm install -g bun
   ```

2. **Clear bun cache**:
   ```bash
   bun pm cache rm
   rm -rf node_modules
   rm bun.lock
   bun install
   ```

3. **Node version issues**:
   ```bash
   # Check Node version
   node --version  # Should be 18+
   
   # Use nvm to switch versions (if available)
   nvm use 18
   ```

4. **Workspace issues**:
   ```bash
   # Reinstall all workspace dependencies
   bun install
   ```

**Prevention**: Use specified Node.js and bun versions.

</details>

---

## 🗄️ Database Issues

### Connection Problems

<details>
<summary>🔌 Database connection refused</summary>

**Problem**: Backend cannot connect to PostgreSQL.

**Solutions**:
1. **Check PostgreSQL container**:
   ```bash
   docker compose ps db
   docker compose logs db
   ```

2. **Restart database**:
   ```bash
   docker compose restart db
   ```

3. **Check database initialization**:
   ```bash
   docker compose logs db-init
   ```

4. **Manual database initialization**:
   ```bash
   cd backend
   uv run python init_db.py
   ```

5. **Verify environment variables**:
   ```bash
   # Check .env file
   grep POSTGRES backend/.env
   ```

**Common causes**:
- PostgreSQL container not running
- Incorrect database credentials
- Database not initialized
- Port conflicts (5432 already in use)

</details>

<details>
<summary>🔒 Authentication failed for user</summary>

**Problem**: Database authentication errors.

**Solutions**:
1. **Reset database**:
   ```bash
   docker compose down -v
   docker compose up -d db
   cd backend
   uv run python init_db.py
   ```

2. **Check password in environment**:
   ```bash
   # Verify POSTGRES_PASSWORD matches in all env files
   grep POSTGRES_PASSWORD backend/.env
   ```

3. **Manual password reset**:
   ```bash
   docker compose exec db psql -U postgres -c "ALTER USER postgres PASSWORD 'newpassword';"
   ```

**Prevention**: Ensure consistent database passwords across all configuration files.

</details>

<details>
<summary>📊 pgvector extension issues</summary>

**Problem**: Vector operations fail or extension not found.

**Solutions**:
1. **Verify pgvector installation**:
   ```bash
   docker compose exec db psql -U postgres -c "SELECT * FROM pg_extension WHERE extname = 'vector';"
   ```

2. **Install pgvector manually**:
   ```bash
   docker compose exec db psql -U postgres -c "CREATE EXTENSION IF NOT EXISTS vector;"
   ```

3. **Use correct base image**:
   ```yaml
   # In docker-compose.yml
   db:
     image: pgvector/pgvector:pg16  # Ensure this image is used
   ```

4. **Recreate database with extension**:
   ```bash
   docker compose down -v
   docker compose up -d
   ```

**Prevention**: Always use the pgvector/pgvector Docker image.

</details>

---

## 🔑 Authentication & Authorization Issues

### OIDC login fails for a specific tenant

**Symptoms**
- Frontend displays `LoginError` along with a `correlationId`
- Backend logs only show a 4xx/5xx status without context

**Resolution**
1. Enable the OIDC debug toggle temporarily:
   ```bash
   curl -X POST https://api.eneo.local/api/v1/sysadmin/observability/oidc-debug/ \
     -H "X-API-Key: {SUPER_API_KEY}" \
     -H "Content-Type: application/json" \
     -d '{"enabled": true, "duration_minutes": 10, "reason": "tenant-login-incident"}'
   ```
2. Ask the tenant to retry or reproduce the login. Copy the `correlationId` surfaced in the UI.
3. Filter server logs for that ID:
   ```bash
   journalctl -u backend.service -o cat | jq 'select(.correlation_id=="<ID>")'
   ```
4. Match the `[OIDC DEBUG] …` breadcrumb with the table in the [Multi-Tenant OIDC Setup Guide](./MULTITENANT_OIDC_SETUP_GUIDE.md#32-trace-the-correlation-id) to pinpoint the exact misconfiguration (domain, user, tenant mismatch, etc.).
5. Update the tenant federation config or user data, then disable the toggle with a second POST (`{"enabled": false, ...}`).

### JWT Token Problems

<details>
<summary>🔐 JWT token invalid or expired</summary>

**Problem**: Authentication fails with token errors.

**Solutions**:
1. **Sign in again.** The backend signs tokens with its `JWT_SECRET` and
   refuses those that were signed with an earlier value. Only the backend reads
   the secret; the web apps do not.

2. **Replace the secret** only when it is missing or has leaked. Everyone has to
   sign in again. When `API_KEY_HASH_SECRET` is empty, set it to the current
   `JWT_SECRET` first, or API keys stop working too:
   ```bash
   # Generate secure secret
   openssl rand -hex 32

   # backend/.env
   JWT_SECRET=your-new-secret
   ```

3. **Clear browser storage**:
   - Open browser developer tools (F12)
   - Go to Application → Storage
   - Clear localStorage and sessionStorage
   - Refresh page

4. **Recreate the services** (`restart` keeps the old secret):
   ```bash
   docker compose up -d
   ```

**Prevention**: Keep the backend's `JWT_SECRET` when you upgrade or move the installation.

</details>

<details>
<summary>👤 Default user login fails</summary>

**Problem**: Cannot login with default credentials.

**Solutions**:
1. **Verify default user creation**:
   ```bash
   cd backend
   uv run python init_db.py  # This creates default user
   ```

2. **Check default credentials**:
   - Email: `user@example.com`
   - Password: `ChangeMePassword1!`

3. **Reset default user**:
   ```bash
   docker compose exec db psql -U postgres -d eneo -c "DELETE FROM users WHERE email = 'user@example.com';"
   cd backend
   uv run python init_db.py
   ```

4. **Create user manually**:
   ```bash
   # Access database
   docker compose exec db psql -U postgres -d eneo
   
   # Check users table
   SELECT email, username FROM users;
   ```

**Prevention**: Always run `init_db.py` after database setup.

</details>

---

## 🤖 AI Provider Issues

### API Key Problems

<details>
<summary>🔑 AI provider authentication failures</summary>

**Problem**: AI providers return authentication errors.

**Solutions**:
1. **Verify API keys**:
   ```bash
   # Test OpenAI key
   curl -H "Authorization: Bearer $OPENAI_API_KEY" \
        https://api.openai.com/v1/models
   
   # Test Anthropic key
   curl -H "x-api-key: $ANTHROPIC_API_KEY" \
        https://api.anthropic.com/v1/messages \
        -H "Content-Type: application/json" \
        -d '{
          "model": "claude-3-haiku-20240307",
          "max_tokens": 10,
          "messages": [{"role": "user", "content": "Hi"}]
        }'
   ```

2. **Check API key format**:
   - OpenAI: `sk-proj-...` (starts with sk-proj-)
   - Anthropic: `sk-ant-...` (starts with sk-ant-)
   - Azure: Custom format from Azure portal

3. **Verify API quotas**:
   - Check provider dashboard for usage limits
   - Ensure billing is set up correctly
   - Verify rate limits aren't exceeded

4. **Update environment variables**:
   ```bash
   # Edit backend/.env
   OPENAI_API_KEY=sk-proj-your-actual-key
   ANTHROPIC_API_KEY=sk-ant-your-actual-key
   
   # Recreate the services: restart keeps the old values
   docker compose up -d
   ```

**Prevention**: Test API keys independently before configuring Eneo.

</details>

<details>
<summary>⚡ AI responses are slow or timing out</summary>

**Problem**: AI completions take too long or fail.

**Solutions**:
1. **Check provider status**:
   - Visit provider status pages
   - Verify your region/endpoint availability

2. **Optimize request parameters**:
   ```python
   # Reduce max_tokens for faster responses
   # Use faster models (e.g., GPT-3.5 instead of GPT-4)
   # Implement request timeouts
   ```

3. **Implement retries**:
   ```bash
   # Check worker logs for retry attempts
   docker compose logs worker
   ```

4. **Switch providers**:
   ```bash
   # Configure multiple providers for fallback
   # Edit assistant to use different model
   ```

**Prevention**: Configure multiple AI providers for redundancy.

</details>

---

## 🌐 Network & Connectivity Issues

### Port Conflicts

<details>
<summary>🔌 Ports already in use</summary>

**Problem**: Cannot start services due to port conflicts.

**Solutions**:
1. **Check port usage**:
   ```bash
   # Check what's using the ports
   lsof -i :3101  # React development server
   lsof -i :3000  # Svelte
   lsof -i :8123  # Backend (development)
   lsof -i :8000  # Backend (production)
   lsof -i :5432  # PostgreSQL
   lsof -i :6379  # Redis
   ```

2. **Stop conflicting services**: the React development server always uses port
   3101. If an earlier one from this checkout still holds it, restart that one.
   Stop anything else that `lsof` shows the way it was started.
   ```bash
   # From frontend: shows whether this checkout holds the port
   bun run dev:status
   bun run dev:restart

   # If system PostgreSQL is running
   sudo systemctl stop postgresql
   ```

3. **Change ports in configuration**:
   ```yaml
   # docker-compose.yml - change port mapping (Svelte)
   frontend:
     ports:
       - "3001:3000"  # Use 3001 instead of 3000
   ```

**Prevention**: Check for running services before starting Eneo.

</details>

<details>
<summary>🌐 Frontend cannot connect to backend</summary>

**Problem**: Frontend shows connection errors to backend API.

**Solutions**:
1. **Check backend URL configuration**:
   ```bash
   # Development: frontend/apps/web-next/.env.local (Svelte: frontend/apps/web/.env)
   ENEO_BACKEND_URL=http://localhost:8123

   # Production, Svelte only: env_frontend.env
   ENEO_BACKEND_URL=https://your-domain.com         # Public address, used by the browser
   PUBLIC_ENEO_BACKEND_URL=https://your-domain.com  # The same public address
   ENEO_BACKEND_SERVER_URL=http://backend:8000      # Service name, used by the server
   ```

2. **Verify backend is running**:
   ```bash
   curl http://localhost:8123/version  # Development
   curl http://localhost:8000/version  # Production
   ```

3. **Check CORS settings**:
   ```bash
   # Backend logs should show CORS errors if relevant
   docker compose logs backend | grep -i cors
   ```

4. **Network connectivity**:
   ```bash
   # Test from frontend container
   docker compose exec frontend curl http://backend:8000/version
   ```

**Prevention**: Use correct URLs in environment configuration.

</details>

---

## 🚀 Production Deployment Issues

### SSL Certificate Problems

<details>
<summary>🔒 Let's Encrypt certificate acquisition fails</summary>

**Problem**: Traefik cannot obtain SSL certificates.

**Solutions**:
1. **Check domain DNS**:
   ```bash
   nslookup your-domain.com
   dig your-domain.com
   ```

2. **Verify Traefik configuration**:
   ```bash
   docker compose logs traefik
   ```

3. **Check Let's Encrypt rate limits**:
   - Verify you haven't exceeded rate limits
   - Use staging environment first:
   ```yaml
   # In Traefik command
   - "--certificatesresolvers.letsencrypt.acme.caserver=https://acme-staging-v02.api.letsencrypt.org/directory"
   ```

4. **Manual certificate check**:
   ```bash
   # Check certificate status
   docker compose exec traefik cat /letsencrypt/acme.json
   ```

**Prevention**: Test with staging environment before production deployment.

</details>

<details>
<summary>🏗️ Container deployment failures</summary>

**Problem**: Production containers fail to start or crash.

**Solutions**:
1. **Check resource limits**:
   ```bash
   # Monitor resource usage
   docker stats
   free -h
   df -h
   ```

2. **Review container logs**:
   ```bash
   docker compose logs --tail=100 backend
   docker compose logs --tail=100 frontend
   ```

3. **Verify environment configuration**:
   ```bash
   # Check all required environment variables are set
   docker compose config
   ```

4. **Database initialization**:
   ```bash
   # Ensure database is properly initialized
   docker compose logs db-init
   ```

**Prevention**: Test full deployment process in staging environment.

</details>

---

## 📁 File Processing Issues

### Upload Problems

<details>
<summary>📄 File uploads fail or timeout</summary>

**Problem**: Document uploads don't work or are very slow.

**Solutions**:
1. **Check file size limits**:
   - Ask an administrator with the Storage permission to review configured and
     effective values in **Admin > File storage**. Policy changes apply without
     restarting backend or worker.
   - For PostgreSQL-inline session uploads, the effective limit is the smaller
     of the admin policy and the
     [storage limit for files stored in PostgreSQL](deployment/OBJECT_CONTENT.md#storage-limit-for-files-stored-in-postgresql).
   - For object-store session uploads, the effective limit is the smaller of
     the admin policy and the configured portable multipart envelope. The
     constraining source is visible in **Admin > File storage**.

2. **Verify worker is running**:
   ```bash
   docker compose ps worker
   docker compose logs worker
   ```

3. **Check file processing logs**:
   ```bash
   # Look for processing errors
   docker compose logs worker | grep -i error
   ```

4. **Test with smaller files**:
   ```bash
   # Try uploading a small text file first
   ```

5. **Check disk space**:
   ```bash
   df -h
   docker system df
   ```

**Prevention**: Monitor disk space and ensure worker service is running.

</details>

<details>
<summary>🔍 Vector search not working</summary>

**Problem**: Semantic search returns no results or errors.

**Solutions**:
1. **Verify pgvector installation**:
   ```bash
   docker compose exec db psql -U postgres -d eneo -c "SELECT * FROM pg_extension WHERE extname = 'vector';"
   ```

2. **Check embedding generation**:
   ```bash
   # Look for embedding generation in worker logs
   docker compose logs worker | grep -i embedding
   ```

3. **Verify embedding model configuration**:
   ```bash
   # Check if embedding models are configured
   docker compose exec db psql -U postgres -d eneo -c "SELECT * FROM embedding_models;"
   ```

4. **Test embeddings manually**:
   ```python
   # In backend container
   cd backend
   uv run python -c "
   from src.eneo.embedding_models.infrastructure.create_embeddings_service import create_embeddings
   print('Testing embeddings...')
   "
   ```

**Prevention**: Ensure pgvector extension and embedding models are properly configured.

</details>

---

## 🔧 Performance Issues

### Slow Response Times

<details>
<summary>⏱️ Application responds slowly</summary>

**Problem**: Eneo feels sluggish or unresponsive.

**Solutions**:
1. **Check system resources**:
   ```bash
   docker stats
   top
   htop  # If available
   ```

2. **Database performance**:
   ```bash
   # Check database connections
   docker compose exec db psql -U postgres -d eneo -c "SELECT count(*) FROM pg_stat_activity;"
   
   # Check slow queries
   docker compose exec db psql -U postgres -d eneo -c "SELECT query, mean_exec_time FROM pg_stat_statements ORDER BY mean_exec_time DESC LIMIT 10;"
   ```

3. **Redis performance**:
   ```bash
   docker compose exec redis redis-cli info memory
   docker compose exec redis redis-cli info stats
   ```

4. **Backend bottlenecks**:
   ```bash
   # Check backend logs for slow requests
   docker compose logs backend | grep -E "(WARNING|ERROR|took|slow)"
   ```

5. **Frontend optimization**:
   ```bash
   # Check network tab in browser dev tools
   # Look for large bundle sizes or slow API calls
   ```

**Performance tuning**:
```bash
# Increase worker processes
# Add database connection pooling
# Implement caching strategies
# Optimize database queries
```

</details>

<details>
<summary>💾 Memory usage too high</summary>

**Problem**: Containers consume excessive memory.

**Solutions**:
1. **Identify memory-heavy containers**:
   ```bash
   docker stats --format "table {{.Container}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}"
   ```

2. **Optimize backend memory**:
   ```bash
   # Reduce worker processes
   # Implement pagination for large datasets
   # Clear unused variables in Python
   ```

3. **Database optimization**:
   ```bash
   # Adjust PostgreSQL memory settings
   docker compose exec db psql -U postgres -c "SHOW shared_buffers;"
   ```

4. **Set container limits**:
   ```yaml
   # In docker-compose.yml
   backend:
     deploy:
       resources:
         limits:
           memory: 512M
   ```

**Prevention**: Monitor memory usage and set appropriate container limits.

</details>

---

## 🛠️ Development Issues

### Hot Reload Problems

<details>
<summary>🔄 Frontend hot reload not working</summary>

**Problem**: Changes to frontend code don't trigger reloads.

**Solutions**:
1. **Check file watching**:
   ```bash
   # Increase file watch limits on Linux
   echo fs.inotify.max_user_watches=524288 | sudo tee -a /etc/sysctl.conf
   sudo sysctl -p
   ```

2. **Verify development server**:
   ```bash
   cd frontend
   bun run dev:status
   bun run dev:restart
   ```

3. **Check file permissions**:
   ```bash
   # From frontend: ensure files are writable
   ls -la apps/web-next/src/
   ```

4. **WSL-specific issues**:
   ```bash
   # Move project to WSL filesystem
   cp -r /mnt/c/project ~/project
   cd ~/project
   ```

**Prevention**: Use native filesystem paths in WSL environments.

</details>

<details>
<summary>🐍 Backend auto-reload not working</summary>

**Problem**: Backend changes require manual restart.

**Solutions**:
1. **Verify development mode**:
   ```bash
   cd backend
   uv run uvicorn src.eneo.server.main:app --reload --host 0.0.0.0 --port 8000
   ```

2. **Check file watching**:
   ```python
   # In main.py, ensure reload=True in development
   if __name__ == "__main__":
       uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
   ```

3. **File permissions**:
   ```bash
   # Ensure Python files are readable
   find src/ -name "*.py" -exec chmod 644 {} \;
   ```

**Prevention**: Use development-specific startup commands.

</details>

---

## 🔍 Debugging Tools

### Useful Commands

**Container debugging**:
```bash
# Access container shell
docker compose exec backend bash
docker compose exec frontend sh
docker compose exec db psql -U postgres -d eneo

# Check container details
docker inspect eneo_backend
docker compose config

# Resource monitoring
docker stats --no-stream
docker system df
```

**Log analysis**:
```bash
# Follow logs in real-time
docker compose logs -f backend

# Search logs for errors
docker compose logs backend | grep -i error

# Save logs to file
docker compose logs > eneo-logs.txt

# Check log rotation
docker inspect eneo_backend | grep -i log
```

**Database debugging**:
```bash
# Connect to database
docker compose exec db psql -U postgres -d eneo

# Common queries
SELECT * FROM users LIMIT 5;
SELECT * FROM assistants LIMIT 5;
SELECT * FROM sessions ORDER BY created_at DESC LIMIT 10;

# Check database size
SELECT pg_database_size('eneo');

# Active connections
SELECT count(*) FROM pg_stat_activity WHERE datname = 'eneo';
```

**Network debugging**:
```bash
# Test internal connectivity
docker compose exec frontend curl http://backend:8000/version
docker compose exec backend curl http://redis:6379

# Port scanning
nmap -p 3000,8000,5432,6379 localhost

# DNS resolution
docker compose exec frontend nslookup backend
```

**Worker cron jobs**:
```bash
# List every scheduled job and the queue that owns it
docker compose exec worker run-cron --list

# Run one now instead of waiting for its schedule, e.g. the hourly crawl scheduler.
# The owning worker executes it exactly as on schedule; follow that worker's log.
docker compose exec worker run-cron crawl_all_websites
docker compose logs -f worker | grep -E "crawl_all_websites|websites due|admission"
```

If the admin crawler overview shows no scheduled crawls, check the worker log for
`Failed to admit scheduled crawl`: the scheduler logs one entry per website it
could not admit and still reports the cron run as successful.

---

## 📞 Getting Additional Help

### When to Seek Help

**Community Support**:
- GitHub Issues for bugs and feature requests
- GitHub Discussions for questions and ideas
- Check existing issues before creating new ones

**Enterprise Support**:
- Email: digitalisering@sundsvall.se
- Include detailed error logs
- Specify your environment (development/production)
- Describe reproduction steps

### Information to Include

When reporting issues, include:

1. **Environment details**:
   ```bash
   docker --version
   docker compose version
   uname -a  # Operating system
   ```

2. **Service status**:
   ```bash
   docker compose ps
   docker compose logs --tail=50
   ```

3. **Configuration files**:
   - Environment variables (remove sensitive data)
   - Docker Compose configuration
   - Error messages and stack traces

4. **Reproduction steps**:
   - Exact commands that cause the issue
   - Expected vs actual behavior
   - Screenshots if relevant

5. **Trace ID (when reporting an API error)**:
   - From the browser: read the `X-Trace-Id` response header for the failing request (DevTools → Network → Response Headers). On error pages it is also available as `$page.error.traceId`.
   - From the backend: every log line emitted during the request shares the same `trace_id` top-level field; filter your log aggregator by `trace_id="<value>"`.
   - For unhandled 500 errors, the response body also contains a short `error_id` that appears on the originating exception log line. Quoting either ID lets support locate the exact failure.
   - For the full ID contract and log schema, see [OBSERVABILITY.md](./OBSERVABILITY.md).

---

## 📋 Maintenance Tasks

### Regular Maintenance

**Daily**:
```bash
# Check service health
docker compose ps

# Monitor disk usage
df -h

# Review error logs
docker compose logs --since=24h | grep -i error
```

**Weekly**:
```bash
# Update container images
docker compose pull
docker compose up -d

# Clean up unused Docker resources
docker system prune -f

# Database maintenance
docker compose exec db vacuumdb -U postgres -d eneo --analyze
```

**Monthly**:
```bash
# Full system backup
# Review and rotate logs
# Update dependencies
# Security patches
```

---

Remember: Most issues can be resolved by checking logs, verifying configuration, and ensuring all services are running properly. When in doubt, restart the affected services and check the logs for detailed error messages.
