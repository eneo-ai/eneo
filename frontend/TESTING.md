# Frontend testing guide

## React development

The React beta lives in `apps/web-next`. From `frontend/`, run
`bun run test:web-next` for Vitest or `bun run test:watch` while editing.
CI splits the same suite across two parallel jobs. Both must pass. To reproduce
one job, run `bun run --filter '@eneo/web-next' test --shard=1/2` or change the
index to `2/2`. Local runs without a shard still cover the whole suite.
`bun run test` checks the development lifecycle and both apps.

Choose the least expensive layer that reproduces the failure. Confirm a
regression test fails for the intended reason before relying on it.

| Failure to catch | Where to test it |
| --- | --- |
| Incorrect conversion, validation or state transition | Vitest in Node with representative inputs and boundary cases. |
| A form loses its draft, a filter stays active, a card shows the wrong count or the tablet renders the phone view | A React test in jsdom. Use `renderInApp`, `setViewport` and controlled API responses. Check the user action, request and resulting DOM. See the [admin user filter](apps/web-next/src/features/admin/users/users-page.test.tsx). |
| CSS hides a control, the focus ring disappears, a touch target is too small or text overflows | Chromium with real styles and input. For measurement helpers use a standalone HTML fixture when it reproduces the bug. A simulated viewport only drives media queries in jsdom. |
| A request fails under production CSP, login or permissions break, a streamed answer stops, or a worker never completes an upload | A [Playwright journey against FastAPI](#react-vite-and-fastapi). Verify the boundary that can fail, including persistence after reload where relevant. |

For example, the React filter test checks the dialog, count and clear action.
The browser test checks the real query and the list FastAPI returns. A React
test can check which card renders while Chromium checks whether it fits on
screen. When moving a case, retain evidence for each browser or server risk.
See [Web-next browser checks](#web-next-browser-checks) for when CI runs each layer.

## Svelte maintenance

The following three layers cover `apps/web`. Use `bun run test:watch:web`
for Svelte watch mode from the workspace root.

### The three layers

| Layer | Tool | Runs in | File suffix | Use it for |
| --- | --- | --- | --- | --- |
| **Unit** | Vitest (`server` project, Node) | Node | `*.test.ts` | Pure functions: formatters, parsers, diffing, business logic. Fast, no DOM. |
| **Component** | Vitest browser mode (`client` project, real Chromium via Playwright) | Chromium | `*.svelte.test.ts` | A single Svelte component's rendered output and behaviour (props, events, conditional rendering). |
| **End-to-end** | Playwright | Built app + full stack | `tests/*.spec.ts` | Real user flows across pages and the backend (login, send a chat message, admin actions). |

Rule of thumb: **push tests down**. If logic can be a pure function, unit-test it.
If it's component rendering, component-test it. Reserve E2E for flows that only
make sense against the real, running system — those are the slowest and most
expensive to maintain, so keep them few and high-value.

Why component tests run in a real browser and not jsdom: Svelte 5 runes, `$effect`,
and transitions don't behave correctly under jsdom. Vitest browser mode renders in
headless Chromium (driven by Playwright), which is both correct and the path the
Svelte team now recommends.

## Running the Svelte tests

All commands run from `frontend/` (or `frontend/apps/web/`).

**Run everything with one command.** From `frontend/apps/web`:

```bash
bun run test:all   # installs Chromium if missing → unit + component → E2E
```

`test:all` is the low-friction entry point: it ensures the Chromium binary is
present (idempotent — a no-op once installed), runs the Vitest unit + component
layer, then the Playwright E2E suite (which brings its own backend stack up and
down). Needs Docker running for the E2E part. Everything below is the same steps
broken out for when you want to run just one layer.

```bash
# Unit + component (both Vitest projects), one-shot — what CI runs
bun run --filter @eneo/web test:unit

# Same, but watch mode for local development
bun run --filter @eneo/web test:unit:watch

# Only one project
cd apps/web && bun run vitest run --project server   # unit only
cd apps/web && bun run vitest run --project client   # component only

# A single file
cd apps/web && bun run vitest run src/lib/core/formatting/formatBytes.test.ts
```

`test:all` installs Chromium for you; to do it by hand (e.g. before running only
the component layer):

```bash
cd frontend && bun x playwright install chromium chromium-headless-shell
```

### End-to-end

E2E runs the built app against an **isolated test backend** — never your dev or
prod stack. The stack (`docker-compose.e2e.yml` at the repo root) is prod-safe by
construction:

- it brings its **own throwaway postgres + redis** (in-memory, no volumes), so it
  never touches your dev/prod database and your local db can be in any state;
- every outbound model key is overridden with a dummy, so it can't reach a real
  LLM provider even if a flow tries to;
- it reuses the already-built devcontainer image, so it ships nothing into any
  production image.

The stack is **ephemeral and managed for you**: `bun run test:e2e` brings up its
own throwaway postgres + redis + backend (seeded fresh), runs the suite, then
removes everything. Each run starts from a clean, known database.

```bash
cd frontend/apps/web && bun run test:e2e          # up → seed → run → down
cd frontend/apps/web && bun run test:e2e --ui     # interactive runner
cd frontend/apps/web && bun run test:e2e --list   # discover tests, no stack

# Iterating on specs? Manage the stack yourself and skip up/down each run:
docker compose -f docker-compose.e2e.yml up -d --wait
E2E_MANAGE_STACK=0 bun run test:e2e
docker compose -f docker-compose.e2e.yml down
```

The reused Linux `backend_venv` must match this checkout's `backend/uv.lock`.
Synchronize it through the usual devcontainer setup after a branch adds a Python
dependency. A host Python environment does not update that mounted environment.
The backend healthcheck requires an HTTP response from `/api/livez`, since a
listening Gunicorn socket can precede a worker import failure. For startup
failures, inspect the `e2e-backend` logs before running browser tests.

The suite authenticates once (`auth.setup.ts` logs in the seeded user and saves a
session to `playwright/.auth/`), then every spec reuses that session — login is
exercised for real, but each test starts authenticated.

**Runs alongside `vite dev`.** The E2E web server runs `vite build` + `preview`,
but into a *separate* SvelteKit output dir (`SVELTE_KIT_OUT_DIR=.svelte-kit-e2e`,
set in `playwright.config.ts` and honoured by `svelte.config.js`). It never writes
the `.svelte-kit` your dev server uses, so you can keep developing while the suite
runs — no more blank-page corruption, no need to stop dev first. The seeded login
is `e2e@example.com` / `E2ePassword123!` in tenant `E2ETenant`.

**Deterministic chat.** The stack includes a tiny OpenAI-compatible **mock model
server** (`e2e/mock_model_server.py`); `e2e/seed.py` seeds a default completion
model whose provider `endpoint` points at it, so chat completions return a fixed
string (`E2E mock completion: pong`) — fast, free, and identical every run. It
also seeds a default embedding model on the same mock (`/v1/embeddings` returns
vectors hashed from the input), so new spaces can create collections and
embedding text or files works. No real provider is ever called. Credentials are
encrypted as in production, with a fixed, public test `ENCRYPTION_KEY` set in both
`docker-compose.e2e*.yml` files: `e2e/seed.py` stores the seeded provider's
(meaningless) API key encrypted with it, and a provider added in the UI is
encrypted by the backend, so specs can add providers too.

> **Status:** the suite covers login, rejected credentials, unauthenticated
> redirects, authenticated landing, primary navigation, account data, logout,
> deterministic chat streaming, and reopening persisted chat history. It runs in
> CI on every PR via the `Frontend E2E` job, and locally with `bun run test:all`
> (or `bun run test:e2e`).

### E2E coverage strategy

Keep the E2E layer focused on high-value user journeys that cross the browser,
SvelteKit, and backend boundary. Rendering variants and pure business logic
belong in component or unit tests.

The prioritized flow plan, including mandatory CI candidates and required test
infrastructure, is documented in
[`E2E_FLOW_PLAN.md`](./E2E_FLOW_PLAN.md).

| Area                | Covered now                                                                                   | Next high-value coverage                                                              |
| ------------------- | --------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| Authentication      | Successful login, rejected credentials, protected-route redirect, logout/session invalidation | Expired sessions, OIDC callback failures, tenant switching                            |
| App shell           | Authenticated landing, primary navigation, admin access, account details                      | Mobile navigation, permission-restricted navigation                                   |
| Chat                | Send, stream, persist, reopen, reload                                                         | New conversation, rename/delete history, attachments, model switching, error recovery |
| Spaces              | Navigation to the space list                                                                  | Create/edit/delete a shared space, member permissions                                 |
| Assistants and apps | Route loading only through shared navigation                                                  | Create, configure, publish, run, and delete                                           |
| Knowledge           | Not covered end-to-end                                                                        | Upload/index/delete a document, collection and website lifecycle                      |
| Administration      | Admin shell loads                                                                             | User lifecycle, roles, model/provider configuration, audit logs                       |

Prioritize one happy path and one failure or permission path for each critical
workflow. Seed deterministic fixtures in `e2e/seed.py` instead of relying on test
ordering, production data, or third-party services.

## React, Vite and FastAPI

The React app's full Playwright suite requires a production build served by
FastAPI. Set `E2E_USER` and `E2E_PASSWORD` for the isolated stack's seeded user,
then run from the repository root:

```bash
(
  set -e
  trap 'docker compose -f docker-compose.e2e.ci.yml -f docker-compose.e2e.web-app.yml down -v' EXIT
  docker compose -f docker-compose.e2e.ci.yml -f docker-compose.e2e.web-app.yml up -d --build --wait
  mkdir -p frontend/apps/web-next/node_modules/.cache
  docker compose -f docker-compose.e2e.ci.yml -f docker-compose.e2e.web-app.yml cp \
    e2e-backend:/app/web-bundle-report.json frontend/apps/web-next/node_modules/.cache/vite-bundle-report.json
  (cd frontend/apps/web-next && E2E_BASE_URL=http://localhost:8124 bun run test:e2e --grep-invert '@upload-worker')

  docker compose -f docker-compose.e2e.ci.yml -f docker-compose.e2e.web-app.yml exec -T -d \
    e2e-backend sh -c 'exec /app/.venv/bin/worker >/proc/1/fd/1 2>/proc/1/fd/2'
  worker_ready=false
  for _ in $(seq 1 15); do
    if docker compose -f docker-compose.e2e.ci.yml -f docker-compose.e2e.web-app.yml exec -T \
      e2e-backend /app/.venv/bin/worker --check; then
      worker_ready=true
      break
    fi
    sleep 2
  done
  [ "$worker_ready" = true ] || { echo "Upload worker did not become healthy" >&2; exit 1; }
  (cd frontend/apps/web-next && E2E_BASE_URL=http://localhost:8124 \
    PLAYWRIGHT_HTML_OUTPUT_DIR=playwright-report/upload-worker \
    bun run test:e2e --grep '@upload-worker' --output test-results/upload-worker)
)
```

Copy the module report from the running image: fault-injection tests need the
exact chunk filenames that image serves. Do not rebuild a mounted `dist/` while
FastAPI is running; it reads its HTML once at startup. Use `localhost`,
since the stack's `127.0.0.1` address is the separate MCP content origin. To run
selected cases, append their paths, for example `tests/csp.spec.ts`.

Run the ordinary suite before starting the worker: app-result tests require
pending jobs to stay queued. Only the native 25 MiB upload carries
`@upload-worker`. Both phases use normal success gating and separate output
and HTML report directories so the second run preserves the first run's results.
The worker may drain earlier app jobs after their assertions have finished.

The existing worker runs inside the backend container so knowledge ingestion
shares its staged files and environment. Start it once per stack. Its output
joins the container logs, and the cleanup trap stops it with the backend on
success or failure. The web-app overlay sets a 32 MiB inline storage ceiling.
The native upload test raises the knowledge policy through the admin API and
restores it using the current revision; production defaults and seed policy
are unchanged.

CI enables both backend settings through `docker-compose.e2e.web-app.yml`.
Each matrix job has its own stack. See [Web-next browser checks](#web-next-browser-checks)
for PR selection, full runs and commands to inspect the split.

The first phase writes `test-results-fastapi/` and the CI HTML report in
`playwright-report-fastapi/`. The upload phase writes `test-results/upload-worker/`
and `playwright-report/upload-worker/`. All four are ignored by Git and uploaded
by CI. `E2E_BASE_URL` is required;
Playwright starts no server. Use `bun run dev` for interactive development, not
this suite: the development server has neither production CSP nor hashed chunks.

#### An open tab across a deployment

`tests/two-release.spec.ts` exercises actual replacement builds. It is a manual
release check. CI verifies that all four cases can be listed and keeps them
out of the single-build test count. Run them before releasing changes to
deployment recovery or cached chunks. Set `TWO_RELEASE_SWAP_CMD` to a local
executable for this run only. The executable receives
one argument, `A` or `B`, and must replace the server on the same origin, wait
until it is ready, and exit nonzero on failure. Keep the database, signing keys
and seeded credentials unchanged between releases. Run this against an isolated
test stack.

Prepare both builds before starting the test:

- Build A from the candidate source; serve it with backend `APP_REVISION=release-A`.
- For B, change `AdminUsersPage`'s `PageHeader` title in
  `src/features/admin/users/users-page.tsx` to `Users release B`, and append
  ` release B` to the clipboard renderer's `plainText` in
  `src/components/ai-elements/answer-clipboard.ts`. Build it separately and use
  backend `APP_REVISION=release-B`. Restore the original source after both builds.
- Swap the complete served build and restart FastAPI; replacing files under a
  running process does not replace its cached HTML. Do not retain A's assets in B:
  this test must encounter real missing chunks.

From `frontend/apps/web-next`, with the seeded credentials already exported:

```bash
E2E_BASE_URL=http://localhost:8124 TWO_RELEASE_SWAP_CMD=/absolute/path/to/swap-release \
  bun run test:e2e tests/two-release.spec.ts --project=smoke --no-deps
```

The spec signs in for each case. It checks an unvisited route, cancellation and
confirmation with an unsent question in new and saved conversations, and a lazy
clipboard feature. Staying must retain the visible, editable composer and URL;
leaving must reach usable B with one reload and no second confirmation. Native
reload cancellation and dirty document edits are also covered by
`chat-draft.spec.ts` and `navigation.spec.ts`. The deployment observations are
attached to the Playwright report.

## Writing tests

### Unit test (`*.test.ts`)

Plain Vitest. Import the function, assert on its output.

```ts
import { expect, test } from "vitest";
import { formatBytes } from "./formatBytes";

test("formats kilobytes", () => {
  expect(formatBytes(1024)).toEqual("1 KB");
});
```

### Component test (`*.svelte.test.ts`)

The `.svelte.test.ts` suffix is what routes the file to the browser-mode `client`
project — don't use a plain `.test.ts` for component tests. Render with
`vitest-browser-svelte`, locate elements with `page`, assert with `expect.element`.

See `src/lib/components/ui/badge/badge.svelte.test.ts` for the reference example:

```ts
import { createRawSnippet } from "svelte";
import { describe, expect, it } from "vitest";
import { page } from "@vitest/browser/context";
import { render } from "vitest-browser-svelte";
import { Badge } from "./index.js";

describe("Badge", () => {
  it("renders its content", async () => {
    render(Badge, {
      // Passing snippet children from a test requires createRawSnippet.
      children: createRawSnippet(() => ({ render: () => `<span>Active</span>` }))
    });
    await expect.element(page.getByText("Active")).toBeVisible();
  });
});
```

Notes:
- `render` auto-cleans between tests — no manual teardown.
- Prefer accessible locators (`getByRole`, `getByText`, `getByLabelText`) over CSS
  selectors; they double as accessibility checks.
- `expect.element(...)` retries until the assertion passes or times out, so you
  rarely need manual waits.
- Components that render human-facing text use Paraglide `m.*` messages. Those
  compile during the test build, so assert against the rendered English string (or
  query by role/structure to stay language-agnostic).

### E2E test (`tests/*.spec.ts`)

Standard Playwright. `baseURL` is preconfigured, so navigate with relative paths.
Specs run in the `chromium` project, which **starts already authenticated** via the
session saved by `auth.setup.ts` — so just navigate into the app. The reference
specs:

- `tests/auth.setup.ts` — logs in through the real UI and persists the session.
- `tests/authenticated.spec.ts` — a logged-in user reaches the chat workspace.
- `tests/smoke.spec.ts` — an anonymous visitor is redirected to login (opts out of
  the shared session with `test.use({ storageState: { cookies: [], origins: [] } })`).

```ts
import { expect, test } from "@playwright/test";

test("authenticated user lands in the personal chat workspace", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/spaces\/personal\/chat/);
  await expect(page.getByRole("navigation").first()).toBeVisible();
});
```

Prefer stable, language-agnostic locators (`input[name="email"]`,
`button[type="submit"]`, `getByRole`) over text — the UI is localized via
Paraglide `m.*`.

## Accessibility (WCAG)

The embeddable widget runs on other organisations' websites, which are bound by
the accessibility law (EN 301 549 / WCAG), so its accessibility is tested in
layers that each fail CI. Automated checks find roughly half of WCAG problems;
the rest needs a person with a screen reader.

| Layer | What it catches | Where |
| --- | --- | --- |
| Svelte a11y warnings | Missing `alt`, click handlers without keyboard support, invalid ARIA; `svelte-check --fail-on-warnings` turns every warning into an error | `bun run check` (`apps/web`, `packages/ui`) |
| axe in component tests | Every WCAG 2.0–2.2 A/AA rule, contrast included, in light and dark: the chat, its error and single-turn states, the paused notice | `WidgetChat.svelte.test.ts`, `WidgetUnavailable.svelte.test.ts` |
| Virtual screen reader | What a screen reader user hears: reading order of landmarks, headings and labels, and what live regions announce (each answer once, never the stream, the vote acknowledgement, the paused notice) | The same files, with `@guidepup/virtual-screen-reader` |
| Layout | Reflow at 320 px (1.4.10), WCAG text spacing (1.4.12) and a short, zoomed panel, without clipped content or sideways scrolling | `WidgetChat.svelte.test.ts` |
| Loader | Dialog semantics, modal full screen with the host page inert, Escape on the host page, focus return | `packages/widget-loader/src/element.test.ts` |
| E2E | axe on the host page and the frame together (closed, open, full-screen notice), ARIA snapshots of the launcher, dialog and chat, the keyboard flow | `tests/widget-embed.spec.ts` |

When writing these tests:

- Run axe with the WCAG tags (`wcag2a` … `wcag22aa`) and fail on any violation;
  axe's impact rating says nothing about conformance.
- Assert announcements through the virtual screen reader, not a live region's
  text: `virtual.start({ container: document.body })`, act, then read the
  `polite:`/`assertive:` entries of `virtual.spokenPhraseLog()`. Stop it in a
  `finally`.
- A live region must exist before its text changes; one rendered together with
  its text is not announced (real screen readers make an exception for
  `role="alert"`). The same text twice is only announced when the region is
  emptied in between, see `lib/features/widget/announcer.svelte.ts`.
- Prove the negative: break the markup a test guards and watch it fail.

Not automated yet: real screen readers (NVDA, JAWS, VoiceOver, TalkBack).
Guidepup can drive NVDA and VoiceOver in CI; until that is set up, test the
widget with them by hand before a release.

## Widget test ownership

Framework-neutral widget contracts live in `packages/eneo-js/src/widgets/`:
visitor identity/rotation/storage, install snippets, origin validation,
colour calculations, template locks/publication summaries and the iframe bridge.
Their Node tests run once for both apps through the existing SDK test command.
The Python policy test owns the cross-language budget-ceiling contract; there is no mirrored frontend source-reading test.

Keep component tests for each UI's rendering, focus, announcements, feedback
and editor state. Markdown announcements use different parsers in the apps,
and autosave uses different reactive integrations: their app-specific tests
remain useful. Keep backend unit, HTTP, real-PostgreSQL/Redis concurrency,
retention and migration tests; these protect different boundaries.

The worker lifecycle has fast SDK tests (deadline, cancellation, failure,
retry and cookie omission). `proofOfWork.svelte.test.ts` exercises the actual
vendor worker and verifies its signed solution in Chromium. The cross-origin
`widget-embed.spec.ts` flows in both apps run with ALTCHA enabled against the
real backend and the deterministic model. They must not replace the worker
or its solution with a test bypass. The loader's immutable-byte and frozen
bridge contracts remain independent of the current apps.

For a test removal, identify the surviving test and the same failure it
catches. Similar names across layers are not evidence of duplication. Change
shared owners before removing app copies. Use one worker locally, the global
resource supervisor and the repository's local execution rules.

## AI-assisted workflow

This setup is chosen partly because it has the strongest AI tooling story.

**Component & unit tests — let the model write them.** Vitest is ubiquitous in
training data, so Claude/Copilot generate accurate tests and self-correct from the
clear failure output. A good prompt: _"Write a `*.svelte.test.ts` for
`X.svelte` using vitest-browser-svelte and `page` locators; cover the empty,
loading, and populated states."_ Then run `test:unit:watch` and let it iterate.

**E2E — drive a real browser with Playwright MCP.** The Playwright MCP server lets
an agent open the app, read the accessibility tree, click through a flow, and write
the resulting `*.spec.ts` — far more reliable than guessing selectors. Two ways in:

- Ask the agent to perform the flow through the Playwright MCP tools, then save it
  as a spec.
- Or use Playwright's own codegen to record interactively:
  ```bash
  cd apps/web && bun x playwright codegen http://localhost:4173
  ```

When generating selectors, prefer role/text/label locators (stable) over nth-child
CSS paths (brittle).

## CI

The `changes` job in [ci.yml](../.github/workflows/ci.yml) computes the required
jobs from both sides of the PR diff. Inspect the run summary for the chosen
jobs and route scope. The aggregate `CI` check requires success from every
selected job. A failed, cancelled or skipped required job blocks the PR.
The dependency audit must pass before any browser job starts.

When the plan includes web-next checks, lint, type checking and both Vitest
shards can start in parallel after scope detection. Each job installs its own
dependencies. The type check job first checks the generated route tree for
drift, then runs the type checker and verifies the Playwright selections.
All four jobs must pass. From `frontend/`, run `bun run --filter '@eneo/web-next' lint`
or `bun run --filter '@eneo/web-next' check` to reproduce either command.

### Web-next browser checks

The [planner](../.github/scripts/ci-change-scope.mjs) selects the web-next
browser schedule for a PR targeting `develop`. It compares the GitHub test
merge with its verified target parent so changes already on `develop` do
not widen the PR diff. If the merge parents or base history cannot be
verified, CI runs in full. The **merge queue always runs
all eight groups** on the combined candidate. Push, manual and publication
runs use the full browser schedule. Release PRs keep their existing path-based
checks with all eight groups whenever web-next E2E is required. Use **Run
workflow** on a branch for full validation before queueing.

| Develop PR inputs | Browser and image work |
| --- | --- |
| Only isolated unit test modules | The owning tests still run. No browser stack or image build. |
| Only Python files under `backend/tests/integration/` | Backend quality, tests, migrations and schema checks still run. No browser stack or image build. |
| Only `ui-probes.spec.ts` and/or `responsive-measure.spec.ts` | Chromium renders the test HTML without login or a backend. Web-next checks still run. No image build. |
| Full CI including CI changes, missing diff or unknown repository paths, E2E files outside the probe shortcut, shared styles and UI foundations, routing, authentication and build inputs | Full browser suite when required. |
| Other changes that require web-next E2E | Three isolated stacks. Other language, Svelte and image checks keep their usual scope. |

The minimal PR schedule has three groups.

- **pr-flows** covers production boot, login, session expiry, CSP, streaming
  and stopping chat, drafts, editor creation and retry, role changes, widgets,
  app results and migration contracts. The upload worker starts on this stack
  only, after pending-result assertions. The native upload runs last.
- **pr-phone** checks every testable route with axe in light mode and the
  responsive contract at 390 × 844. It also runs the standalone Chromium probes
  and cold layout checks for login, dashboard, spaces list and chat.
- **pr-walks** checks keyboard focus, 200% text and spacing, forced colours,
  dark phone axe and 667 × 300 landscape layout on all ten core screens and
  affected routes. It runs the remaining cold layout checks on the assistant
  editor, admin users, password, admin API keys, a knowledge collection, an
  app result and any additional routes.

The planner combines known feature areas across the diff. For example, a
change to chat and Skills adds both sets of journeys and both sets of routes
to the core. Knowledge changes also bring in SharePoint tests. Other domains
get the core checks. The [matrix](../.github/scripts/ci-web-next-matrix.mjs)
lists the flow files. Use `@pr-core` for a single critical journey in a larger
file. Add the corresponding area in the [route inventory](apps/web-next/tests/responsive-routes.ts)
and its tests when a new feature needs extra coverage. Only `pr-walks` sets
`E2E_WALK_SCOPE`. A missing core route or an unknown scope fails validation.

Cases outside the sample can first fail in the queue, including dialog axe
scans, motion, rotation and additional tablet, theme and phone variants.
Keep a case in the PR sample when it covers a distinct, high-impact failure
that cheaper tests miss. Track queue-only failures and retries as well as PR
time. For timing, measure workflow creation through the final CI gate, including
runner waits and setup. Sum job durations separately for runner consumption.

Each group installs dependencies and Chromium while its own backend builds.
Each has one Playwright worker, one retry in CI and its own report. Full runs
retain the odd/even split for cold layout checks. In both schedules each cold
check gets a fresh context with the cache disabled, 4× CPU slowdown, Fast 4G
and three seconds to observe shifts after the page settles.

Each route's text checks share a phone visit with separate steps for 200% text
and WCAG spacing. The test restores the original font setting and reopens
the route if content, geometry or measured violations change. Editor tests
share an authenticated page only for API setup
and use separate browser contexts and fresh records.

The rotation check opens the dialogs listed on each selected route in
`tests/responsive-routes.ts` and also tries newly discovered create buttons.
Use `CONTRACT_ROUTES` to narrow the check to a route with an editable dialog.
For the deactivated organisation screen the browser fixture simulates a
suspended organisation at startup and verifies the heading before measuring.

From the repository root with frontend dependencies installed, inspect a diff
and verify the schedules without starting a stack.

```bash
GITHUB_BASE_REF=develop node .github/scripts/ci-change-scope.mjs frontend/apps/web-next/src/features/chat/composer.tsx
node --test .github/scripts/ci-contract.test.mjs
node .github/scripts/ci-web-next-e2e-legs.mjs
E2E_WALK_SCOPE=chat,skills node .github/scripts/ci-web-next-e2e-legs.mjs
```

The last two commands list the full suite and the chosen PR sample with
Playwright. Each required case must run in exactly one group or upload phase.
For a local comparison against the [isolated stack](#react-vite-and-fastapi)
with the seeded credentials, run

```bash
cd frontend/apps/web-next
time bun run test:e2e tests/responsive-contract.spec.ts --grep @size-667x300
time E2E_WALK_SCOPE=minimal bun run test:e2e tests/responsive-contract.spec.ts --grep @size-667x300
```

For the standalone probes, run the following from the app directory. The
unreachable URL satisfies the Playwright configuration and makes accidental
dependencies on the stack visible.

```bash
E2E_BASE_URL=http://127.0.0.1:1 bun run test:e2e --no-deps tests/ui-probes.spec.ts tests/responsive-measure.spec.ts
```

## Coverage

Coverage comes from the **Vitest** layer only (unit + component) — it maps cleanly
back to source. E2E is deliberately excluded: Playwright measures the bundled
build, which maps back to Svelte source poorly. Backend coverage is produced
separately by `pytest-cov`.

```bash
cd apps/web && bun run test:coverage   # runs the tests + writes coverage/
```

This writes `apps/web/coverage/`: `index.html` (browse locally), `lcov.info` and
`coverage-summary.json` (for tooling). Config lives in `vite.config.ts` under
`test.coverage` (v8 provider; generated i18n and `*.d.ts`/test files excluded).
The number is **near-zero today** — there are barely any tests yet. That's the
point: it's a baseline to grow from, not a vanity metric.

### Whole-system report — "where is the code untested?"

To see frontend **and** backend coverage in one go — and a ranked list of the
least-covered files so gaps jump out — run the repo-root script:

```bash
scripts/coverage.sh             # frontend + backend UNIT tests (fast, ~2 min)
scripts/coverage.sh --full      # also run backend INTEGRATION tests (accurate, slower)
scripts/coverage.sh --frontend  # frontend only (~11 s)
scripts/coverage.sh --backend   # backend only
scripts/coverage.sh --help
```

It runs the frontend suite on the host and the backend suite inside the
devcontainer (`eneo_devcontainer-eneo-1`, started automatically by your dev
setup), then prints the completely-untested and least-covered files per side and
points at the clickable HTML reports (red lines = untested):

- frontend: `frontend/apps/web/coverage/index.html`
- backend: `backend/htmlcov/index.html` (plus `backend/coverage.json`)

**Accuracy caveat:** coverage only reflects the tests you run. In the default fast
mode the backend integration suite is skipped, so code exercised *only* by
integration tests shows up as a gap (a false negative). Use `--full` for the
picture you can trust — it needs the Docker socket and runs as root in the
container (the testcontainers requirement).

These reports are large (~36 MB frontend + ~42 MB backend) and regenerated every
run, so they're **gitignored — never commit them**. For a tracked "what was it
last time" number, commit a small summary, not the HTML.

**CI does not collect coverage.** Instrumentation cost ~10% wall time on the
backend integration suite (the CI critical path), so the `--cov` flags, coverage
artifacts, and the `Coverage diff` patch-coverage job were dropped for speed.
Coverage is a local-only tool: run `scripts/coverage.sh` as above.

## Gotchas / maintenance

- **Keep `vitest`, `@vitest/browser` and `@vitest/coverage-v8` on the exact same
  version.** A mismatch triggers a "Running mixed versions" warning and can cause
  subtle bugs. They are currently pinned together at `3.2.4`.
- **`@playwright/test` and `playwright` are both pinned exactly at `1.58.2`** (no
  caret) so they can't drift apart. Vitest browser mode imports the `playwright`
  package; if its version drifts from the installed browser build you get
  "Executable doesn't exist" — fix by reinstalling browsers with the
  workspace-local Playwright (`./node_modules/.bin/playwright install`). CI installs
  the browser with the same pinned version (`bun x playwright@1.58.2 install`).
- Component tests need the Chromium binary present; CI installs it explicitly.
- The two Vitest projects are configured in `apps/web/vite.config.ts` under
  `test.projects`. The `server` project excludes `*.svelte.test.ts`; the `client`
  project includes only those.

## Skills, Functions and document workflow acceptance

CI checks the workflow model before starting the browser stacks. To run its
standalone tests from the repository root, use
`python3 -m unittest discover -s e2e -p 'test_*.py'`.

`tests/tool-workflow.spec.ts` uses the opt-in `E2E_WORKFLOW_*` scenarios of
the mock model with the real bundled runtime, file store and document workspace.
The fixture in `e2e/fixtures/workflow.xlsx` has 600 amounts (1–600), totalling
180,300, and one formula without a saved result. The saved-value total is not a
complete recalculated workbook total.

The E2E compose stacks include the runtime. MCP App content uses the backend on
a different origin from the frontend; `E2E_APP_CONTENT_ORIGIN` overrides its
browser address for container-based runs. No separate remote content service is
needed in this isolated setup. The tool runtime has no real external credentials.

The Svelte MCP Apps host has two manual browser checks outside `test:all`
and CI. Run them when changing the host, sandbox proxy, its CSP or a bundled
view. The protocol check uses the Python environment in `backend/.venv`
to render the proxy. Neither check needs a running Eneo server. With backend,
frontend and tool runtime dependencies and Chromium installed, run these
commands from the repository root to test freshly built views.

```bash
bun run --cwd tool-runtime build:views
bun run --cwd frontend/apps/web test:mcp-apps
node --test --test-concurrency=1 frontend/apps/web/scripts/bundled-view-layout.test.mjs
```

See [MCP Apps regression checks](../docs/deployment/MCP_APPS.md#regression-checks)
for the scenarios.

Before release, repeat the following with the default deployed tool-capable model
and one supported alternative. Use an approved test tenant and the synthetic
fixture, and record model/provider identifiers, release revision, enabled
Functions, Skill revision, result and any failed step. Never record credentials
or signed file URLs.

1. Attach an on-demand analysis Skill instructing inspection, full-dataset
   aggregation and disclosure of formula limitations; enable Ask a file, Charts
   and Create a file.
2. Upload the fixture; request rows, a regional chart and a short report. Verify
   the saved-value sum is 180,300, all 601 rows are accounted for, pagination is
   usable, and the missing formula result is disclosed.
3. Ask to revise one paragraph. Check both saved versions after reload. Export
   the selected version to Word and PDF; verify the text matches that version.
4. Disable Ask a file while retaining the Skill. Verify the reply explains the
   missing capability and does not claim a successful analysis.
5. Replace the file-creation provider with one lacking native export support.
   Existing documents must remain readable; unsupported formats must be disabled.
   Restore a compatible provider and verify export returns.

Deterministic E2E passes establish integration behavior, not model quality.
Record real-model results separately; do not report this checklist as completed
unless both models have actually been exercised.
