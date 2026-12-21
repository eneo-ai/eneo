# Eneo Frontend

**React/Vite with Astryx in `apps/web-next` is the primary frontend.**
All new features and improvements go there. SvelteKit in `apps/web` is being
phased out. See [the frontend development policy](../AGENTS.md#frontend-development).

## Setup

Run these commands from `frontend/`. A fresh Dev Container prepares the
environment files and dependencies automatically. For a manual setup, copy
`apps/web-next/.env.example` to `apps/web-next/.env.local` if absent and run
`bun run setup`. Check `ENEO_BACKEND_URL` and the
[backend development settings](apps/web-next/README.md#vite-dev-server),
especially if you already have a `backend/.env`.

### Local dev server

`bun run dev` starts React at `http://localhost:3101`. The server proxies API
requests to FastAPI. Use `bun run dev:svelte` for maintenance on port 3000
with the Svelte UI watcher. See [Svelte setup](apps/web/README.md#local-development).

Both commands build the shared widget loader once for `/widget/v1/eneo.js` and
“Test in Eneo”. Run `bun run --filter @eneo/widget-loader build:dev` again
after changing the loader.

| Action | React | Svelte |
| --- | --- | --- |
| Start | `bun run dev` | `bun run dev:svelte` |
| Status | `bun run dev:status` | `bun run dev:svelte:status` |
| Restart | `bun run dev:restart` | `bun run dev:svelte:restart` |
| Clear caches and restart | `bun run dev:clean` | `bun run dev:svelte:clean` |
| Stop | `bun run dev:stop` | `bun run dev:svelte:stop` |

Each command manages its own app in this checkout. Running it twice reports
the existing server. A different process on the port is left running.
`bun run dev:web-next` still starts Vite directly.

### Formatting & Linting

Workspace-wide `build`, `check`, `lint` and `test` commands include both frontend
apps so shared changes are validated in both.

Prettier is configured for this project, you can format your code before committing either through a format action in your code editor, or by running:

```bash
bun run format
```

The same goes for linting, you can run it via

```bash
bun run lint
```

**Hint:** The linter will also check formatting, so it makes sense to first format your code befor running the linter.

### Testing

The stack is **Vitest** (unit + component) and **Playwright** (E2E). From this directory:

```bash
bun run test          # lifecycle and both web apps' unit + component tests
bun run test:web-next # React/Vite unit + component tests only
bun run test:watch    # React/Vite watch mode for local dev
bun run test:watch:web # Svelte maintenance watch mode
bun run test:e2e      # E2E for both web apps against an isolated throwaway backend (needs Docker)
bun run test:e2e:ui   # React/Vite E2E in Playwright's interactive runner
bun run test:all      # everything (installs Chromium if missing)
```

The first run installs the Chromium browser automatically. See [`TESTING.md`](./TESTING.md)
for the full guide — the three test layers, where each kind of test lives, and how to write one.
