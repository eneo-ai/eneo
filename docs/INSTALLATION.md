# Eneo Development Setup Guide

This guide covers setting up Eneo for development and testing using the DevContainer approach.

> **Production Deployment?** See the [DEPLOYMENT.md](./DEPLOYMENT.md) guide for production setup.

## Quick Overview

- **Development Port**: `8123` (Backend API)
- **Frontend Port**: `3101` for React, `3000` for Svelte maintenance
- **Recommended Setup**: VS Code DevContainer
- **Time to Setup**: ~10 minutes

## Prerequisites

- **Docker Desktop** - [Download here](https://www.docker.com/products/docker-desktop/)
- **VS Code** - [Download here](https://code.visualstudio.com/)
- **Dev Containers Extension** - Install from VS Code marketplace
- **At least one AI provider API key** (OpenAI, Anthropic, etc.)

## DevContainer Setup (5 Steps)

### Step 1: Clone and Open

```bash
git clone https://github.com/eneo-ai/eneo.git
cd eneo
code .
```

### Step 2: Reopen in Container

When VS Code opens:
1. You'll see a notification: "Folder contains a Dev Container configuration"
2. Click **"Reopen in Container"**
3. Wait 2-3 minutes for initial setup (only first time)

> **Note:** If you don't see the notification, install the "Dev Containers" extension from the VS Code marketplace (`ms-vscode-remote.remote-containers`), then reload VS Code.

### Step 3: Configure Environment

New Dev Containers prepare React automatically. If you have existing environment
files, check the [React proxy and browser session settings](../frontend/apps/web-next/README.md#vite-dev-server).
For Svelte maintenance use [the workspace commands](../frontend/README.md#local-dev-server).

Generate an encryption key before saving provider credentials in the admin UI:

```bash
cd backend
uv run python -m eneo.cli.generate_encryption_key
```

Add the generated value and your AI provider key to `backend/.env`:

```bash
ENCRYPTION_KEY=<generated-44-character-key>

# Example for OpenAI
OPENAI_API_KEY=sk-proj-your-actual-key-here

# Optional: Enable additional features
USING_ACCESS_MANAGEMENT=True  # Enables Users tab in admin panel
```

### Step 4: Initialize Database

```bash
cd backend
uv run python init_db.py
```

> **Important**: The `init_db.py` script:
> - Creates an example tenant and user (`user@example.com` / `ChangeMePassword1!`)
> - Runs all database migrations automatically
> - Can be re-run after code updates to apply new migrations

### Step 5: Start Services

Open **3 separate terminals** in VS Code:

**Terminal 1 - Backend API:**
```bash
cd backend
uv run start
```

**Terminal 2 - Frontend:**
```bash
cd frontend
bun run dev
```

**Terminal 3 - Worker (Optional, for document processing and for the crawler & apps to work):**
```bash
cd backend
uv run worker
```

## Verify Installation

1. **Access the Application**
   - Frontend: http://localhost:3101
   - Backend API Docs: http://localhost:8123/docs

2. **Login with Default Credentials**
   - Email: `user@example.com`
   - Password: `ChangeMePassword1!`

3. **Change the Default Password** (Important!)
   - Click the user menu (top-right corner) and open **Account**
   - Under **Password**, select **Change password**

## Essential Configuration

### AI Provider Setup

Configure at least one provider in `backend/.env`:

**OpenAI:**
```bash
OPENAI_API_KEY=sk-proj-...
```

**Anthropic:**
```bash
ANTHROPIC_API_KEY=sk-ant-...
```

**Azure OpenAI:**
```bash
AZURE_API_KEY=your-key
AZURE_ENDPOINT=https://your-resource.openai.azure.com/
AZURE_API_VERSION=2024-02-15-preview
AZURE_MODEL_DEPLOYMENT=gpt-4o
USING_AZURE_MODELS=True
```

### Enable Admin Features

Add these to `backend/.env` for full admin capabilities:

```bash
# Enable user management in admin panel
USING_ACCESS_MANAGEMENT=True

# Access to system admin endpoints
ENEO_SUPER_API_KEY=your-secure-api-key

```

Modules are configured after login in **Admin > Modules** by an administrator
with the `modules` permission. No separate module-management environment key is
required.

Administrators with the Storage permission set upload limits and choose storage
for eligible new File and Icon writes in **Admin > File storage**. Changes take effect
without restarting the backend or worker. Files stored in PostgreSQL also have
a [storage limit](deployment/OBJECT_CONTENT.md#storage-limit-for-files-stored-in-postgresql); leave the deprecated
`OBJECT_CONTENT_INLINE_MAXIMUM_BYTES` unset so that the policy governs.

## Common Issues & Solutions

### Cannot Access "Users" in Admin Panel

Add to `backend/.env`:
```bash
USING_ACCESS_MANAGEMENT=True
```
Then restart the backend.

### An App That Takes Audio Does Not Run

1. Login to admin panel
2. Navigate to **Models** → **Transcription** tab
3. Enable a transcription model (e.g., Whisper)
4. Enable it in the space settings and select it in the app

### File Upload Errors (Large PDFs)

Ask an administrator with the Storage permission to review the configured and
effective limits in **Admin > File storage**. For PostgreSQL-inline session uploads,
the effective limit is the smaller of the admin policy and the
[storage limit for files stored in PostgreSQL](deployment/OBJECT_CONTENT.md#storage-limit-for-files-stored-in-postgresql). For object-store session uploads,
the effective limit is the smaller of the admin policy and the configured
portable multipart envelope. The page identifies which value constrains the
upload. FastAPI/Starlette multipart parsing happens before route admission and
may use temporary disk. Eneo's admission check rejects an oversized File or
Icon before its own capture/spool or any storage mutation. Operators must use
ingress/request-body limits and configure and monitor temporary-disk capacity
to protect that earlier parsing boundary.

Documents within the size limit can still be rejected by the text-extraction
limits (page count, extracted text size, CPU, memory, time). See "Large
documents are rejected or slow to process" in [DEPLOYMENT.md](./DEPLOYMENT.md)
for the `FILE_EXTRACTION_*` settings.

### Login Issues During Development

The frontend is configured to bind to `0.0.0.0` by default (see `vite.config.ts` line 36), which should work in most development environments including WSL.

If you still experience login issues:
1. Verify the backend is running on port 8123: `curl http://localhost:8123/version`
2. Check that the `JWT_SECRET` in `backend/.env` is set
3. Clear your browser cookies and try again

### Database Issues After Code Updates

Re-run the initialization script to apply new migrations:
```bash
cd backend
uv run python init_db.py
```

This safely applies any new database migrations without losing data.

### Port Conflicts

Check if ports are already in use:
```bash
lsof -i :3101   # Frontend
lsof -i :8123   # Backend (development)
lsof -i :5432   # PostgreSQL
lsof -i :6379   # Redis
```

## Development Workflow

### Daily Development

1. **Start DevContainer** - VS Code automatically reconnects
2. **Pull Latest Changes** - `git pull origin develop`
3. **Update Dependencies** (if needed):
   ```bash
   cd backend && uv sync
   cd frontend && bun install
   ```
4. **Apply Migrations** - `cd backend && uv run python init_db.py`
5. **Start Services** - Run the 3 terminal commands

### Install Local Git Hooks

Install the full local hook set once per clone:

```bash
pre-commit install --install-hooks --hook-type pre-commit --hook-type commit-msg --hook-type pre-push
```

This enables:

- staged-file preflight checks before commit
- backend Pyright checks before commit when backend source changed
- commit-message validation
- push-time branch safety
- route metadata checks when route files changed

Full backend tests, frontend type checks/lint/build, and Docker validation run in
CI. The local pre-push hook stays focused on branch safety and route metadata, so
the backend type check is not repeated at both commit and push time. For a WIP
push or a CI rerun on a feature branch where you intentionally want to skip local
hooks, use `git push --no-verify`; do not use it to bypass a real failure before
opening or merging a PR, and do not use it for protected branches such as
`develop` or `main`.

### Testing Your Changes

**Backend Tests:**
```bash
cd backend
uv run pytest                 # Run all tests
uv run pytest tests/api/ -v   # Specific tests with verbose output
```

**Frontend Tests:**
```bash
cd frontend
bun run test          # Run tests
bun run lint          # Check code style
bun run check         # Type checking
```

### Creating Database Migrations

After modifying database models:
```bash
cd backend
uv run alembic revision --autogenerate -m "describe your changes"
uv run alembic upgrade head
```

## Next Steps

1. **Explore the API** - Visit http://localhost:8123/docs
2. **Create Your First Assistant** - Use the web interface
3. **Enable Document Processing** - Start the worker service
4. **Configure Additional Models** - Through the admin panel
5. **Review Architecture** - Check [ARCHITECTURE.md](./ARCHITECTURE.md)

## Additional Resources

- **[Deployment Guide](./DEPLOYMENT.md)** - Production setup
- **[API Documentation](http://localhost:8123/docs)** - Interactive API explorer
- **[GitHub Issues](https://github.com/eneo-ai/eneo/issues)** - Report problems
- **[Discussions](https://github.com/eneo-ai/eneo/discussions)** - Get help

---

**Need Help?** Join our [community discussions](https://github.com/eneo-ai/eneo/discussions) or [report an issue](https://github.com/eneo-ai/eneo/issues).
