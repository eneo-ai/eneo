#!/usr/bin/env node

import fs from "node:fs";
import { execFileSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import { webNextMatrix } from "./ci-web-next-matrix.mjs";

const outputNames = [
  "full",
  "backend",
  "frontend_shared",
  "frontend",
  "frontend_e2e",
  "schema",
  "scripts",
  "route_metadata",
  "docker_backend",
  "docker_frontend",
  "docker_devcontainer",
  "web_next",
  "web_next_e2e",
];

const dockerImages = [
  { image: "backend", context: "./backend", file: "./backend/Dockerfile", build_contexts: "web=./frontend" },
  { image: "frontend", context: "./frontend", file: "./frontend/Dockerfile" },
  { image: "devcontainer", context: "./.devcontainer", file: "./.devcontainer/Dockerfile" },
];

// Paths may select multiple areas. The browser only sees names from this map.
// Other backend and feature changes still get the core journeys and phone walks.
const areas = new Map([
  ["account", "account"], ["admin", "admin"], ["users", "admin"], ["ai-models", "admin"],
  ["completion_models", "admin"], ["model_providers", "admin"], ["apps", "apps"],
  ["assistants", "assistants"], ["help-assistants", "assistants"], ["document-templates", "assistants"],
  ["chat", "chat"], ["conversations", "chat"], ["group-chats", "chat"], ["group_chat", "chat"],
  ["dashboard", "dashboard"], ["knowledge", "knowledge"], ["collections", "knowledge"],
  ["websites", "knowledge"], ["integration", "knowledge"], ["integrations", "knowledge"],
  ["skills", "skills"], ["spaces", "spaces"], ["widget", "widget"], ["widgets", "widget"],
  ["whats_new", "whats-new"], ["whats-new", "whats-new"],
]);

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const eventName = process.env.GITHUB_EVENT_NAME || "pull_request";
  let files = [];
  let benchmark = false;
  let baseRef = process.env.GITHUB_BASE_REF;
  try {
    if (process.argv.includes("--github-event")) {
      const event = JSON.parse(fs.readFileSync(process.env.GITHUB_EVENT_PATH, "utf8"));
      if (eventName === "pull_request") {
        baseRef = event.pull_request?.base?.ref;
        files = pullRequestFiles(event.pull_request, process.env.GITHUB_SHA, process.env.GITHUB_REF);
        benchmark = baseRef === "develop" && event.pull_request.draft === true && files.length > 0
          && process.env.GITHUB_REF === "refs/pull/1759/merge" && process.env.CI_PUBLICATION !== "true";
      }
    } else {
      const filesPath = getArgValue("--files");
      files = filesPath ? fs.readFileSync(filesPath, "utf8").split("\n") : process.argv.slice(2);
    }
  } catch (error) {
    console.error(`::warning::Cannot determine changed files; running full CI. ${error.message}`);
  }
  const plan = planCi(files, eventName, { baseRef, publication: process.env.CI_PUBLICATION === "true" });
  // Temporary draft measurement. Both runs use the same three browser jobs.
  if (benchmark && plan.web_next_e2e) {
    console.error("Browser comparison with the minimal PR sample");
    plan.web_next_walk_scope = "minimal";
    plan.web_next_matrix = webNextMatrix("minimal");
  }
  writeOutputs(plan);
  if (process.env.GITHUB_STEP_SUMMARY) {
    const jobs = Object.entries(plan.expected_jobs).filter(([, required]) => required).map(([job]) => job);
    fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY,
      `## CI scope\n\nEvent: \`${eventName}\`; ${plan.full ? "full validation" : `${files.length} changed paths`}.\n\n`
      + `Required jobs: ${jobs.map((job) => `\`${job}\``).join(", ")}.\n\n`
      + (plan.web_next_e2e ? `Web-next stacks: ${plan.web_next_matrix.include.length}.\n\n` : "")
      + (plan.web_next_walk_scope ? `Sampled walks: \`${plan.web_next_walk_scope}\`.\n\n` : "")
      + `Docker images: ${plan.docker_matrix.include.map(({ image }) => image).join(", ") || "none"}.\n`);
  }
}

function isSha(sha) {
  return typeof sha === "string" && /^[0-9a-f]{40}$/.test(sha);
}

function pullRequestFiles(pr, sha, ref) {
  let base = pr?.base?.sha;
  if (pr?.base?.ref === "develop" && /^refs\/pull\/\d+\/merge$/.test(ref)) {
    // The event can name an older base than the synthetic merge GitHub
    // actually tests. Trust its first parent only after verifying the PR
    // head and the ancestry of the target. Ambiguity triggers full CI.
    if (![base, sha, pr.head?.sha].every(isSha)) throw new Error("Missing PR merge metadata");
    const git = (...args) => execFileSync("git", args, { encoding: "utf8", timeout: 30_000 }).trim();
    const parents = git("show", "-s", "--format=%P", sha).split(" ");
    if (parents.length !== 2 || parents[1] !== pr.head.sha) throw new Error("Unexpected PR merge parents");
    if (base !== parents[0]) {
      git("merge-base", "--is-ancestor", base, parents[0]);
      base = parents[0];
    }
  }
  const files = changedFiles(base, sha);
  console.error(`PR diff from ${base} to ${sha}, ${files.length} paths`);
  return files;
}

export function changedFiles(base, head, cwd = process.cwd()) {
  // Never take the parent of an arbitrary head. The PR can span multiple commits.
  if (![base, head].every(isSha)) {
    throw new Error("A valid base and head SHA are required for scoped CI");
  }
  return execFileSync("git", ["diff", "--no-renames", "--name-only", "-z", base, head, "--"], {
    cwd, encoding: "utf8", timeout: 30_000, maxBuffer: 4 * 1024 * 1024,
  }).split("\0").filter(Boolean);
}

export function planCi(files, eventName, { baseRef, publication = false } = {}) {
  // Only a pull request is scoped to its diff. The merge queue validates everything:
  // its candidate is what lands on develop, image publication reuses that result, and
  // a queued entry's diff leaves out the entries ahead of it. Reusable workflows
  // inherit the caller's event, so pushes, tags and manual publication do the same.
  const scope = eventName === "pull_request" ? classify(files) : allTrue();
  // Only develop has the mandatory full merge-queue run. Keep release PRs,
  // publication, missing metadata and unclassified changes on their usual plan.
  const paths = normalizeFiles(files);
  const eligiblePr = eventName === "pull_request" && baseRef === "develop" && !publication
    && scope.web_next_e2e && !scope.full;
  const probes = eligiblePr && paths.every(isStandaloneProbe);
  const integration = eligiblePr && paths.every(isIntegrationTest);
  if (probes || integration) {
    scope.web_next_e2e = false;
    scope.docker_backend = false;
  }
  // An empty scope runs every route, including on full CI and in the queue.
  const walkScope = eligiblePr && scope.web_next_e2e ? browserScope(paths) : "";

  // Publication builds and checks the backend and frontend images it publishes.
  const images = dockerImages.filter(({ image }) => scope[`docker_${image.replaceAll("-", "_")}`]
    && !(publication && ["backend", "frontend"].includes(image)));
  return {
    ...scope,
    web_next_matrix: scope.web_next_e2e ? webNextMatrix(walkScope) : { include: [] },
    web_next_walk_scope: walkScope,
    web_next_probes: probes,
    docker: images.length > 0,
    docker_matrix: { include: images },
    expected_jobs: {
      changes: true,
      security: true,
      dependencies: true,
      "backend-quality": scope.backend,
      "backend-tests": scope.backend,
      "frontend-shared": scope.frontend_shared,
      frontend: scope.frontend,
      "frontend-e2e": scope.frontend_e2e,
      "frontend-web-next-lint": scope.web_next,
      "frontend-web-next": scope.web_next,
      "frontend-web-next-tests": scope.web_next,
      "frontend-web-next-e2e": scope.web_next_e2e,
      "frontend-web-next-probes": probes,
      "schema-drift": scope.schema,
      "docker-builds": images.length > 0,
    },
  };
}

export function classify(rawFiles) {
  const files = normalizeFiles(rawFiles);

  if (files.length === 0) {
    return allTrue();
  }

  // New or unrecognised runtime/configuration paths must not silently lose
  // coverage when merge candidates are scoped. Documentation alone is safe.
  const full = files.some((file) => isFullCiFile(file) || !isKnownScopeFile(file));
  // Both Python consumers and the web package validate this shared contract.
  const whatsNewContract = files.some((file) => [
    "frontend/packages/whats-new/version-order.cases.json",
    "frontend/packages/whats-new/releases.schema.json",
  ].includes(file));
  const browserRedirectContract = files.includes("frontend/apps/web-next/src/lib/auth/safe-next.cases.json");
  const backend = full || whatsNewContract || browserRedirectContract || files.some(isBackendFile)
    || files.includes("scripts/backend_test_shard.py");
  // Shared packages and developer tooling have an independent gate. The
  // Svelte app and its UI library still run together on maintenance changes.
  const shared = full || files.some((file) =>
    isShippedFrontendFile(file) && !isWebNextFile(file) && !isSvelteAppFile(file));
  const svelteInputs = files.filter(isSvelteInput);
  const frontend = full || svelteInputs.length > 0;
  // Both apps test the release data and the repository validates it on every
  // PR. Content edits alone do not need a Svelte browser stack or image.
  const dockerFrontend = full || svelteInputs.some((file) => file !== "frontend/packages/whats-new/releases.json");
  const webNext =
    full || files.some((file) => isShippedFrontendFile(file) && !isSvelteAppFile(file));
  // A backend test or a React redirect fixture can require Python tests
  // without changing the server the Svelte browser suite runs against.
  const frontendE2e = dockerFrontend || files.some(isE2eFile)
    || files.some((file) => isBackendFile(file) && !file.startsWith("backend/tests/"));
  // Only an entire PR made of isolated test modules can omit browser stacks
  // and images. Keep the normal language checks, including tests and typing.
  // changedFiles includes both paths on a rename, so moving production code
  // into a test directory still exercises the original runtime.
  const unitTestsOnly = files.every(isIsolatedUnitTest);
  const webNextE2e = full || (!unitTestsOnly && (backend || webNext || files.some(isE2eFile)));
  const schema = full || backend || files.some(isSchemaFile);
  // The news vocabulary contract test also depends on the backend permission enum.
  const scripts = full || whatsNewContract || files.some(isScriptTestFile)
    || files.includes("backend/src/eneo/roles/permissions.py");
  const routeMetadata = full || backend || files.includes("scripts/check_route_metadata.py");
  // The backend image also contains the Vite app built from this source revision.
  const dockerBackend = full || (!unitTestsOnly && (backend || webNext));
  const dockerDevcontainer = full || files.some((file) => file.startsWith(".devcontainer/"));

  return {
    full,
    backend,
    frontend_shared: shared,
    frontend,
    frontend_e2e: frontendE2e,
    schema,
    scripts,
    route_metadata: routeMetadata,
    docker_backend: dockerBackend,
    docker_frontend: dockerFrontend,
    docker_devcontainer: dockerDevcontainer,
    web_next: webNext,
    web_next_e2e: webNextE2e,
  };
}

function isKnownScopeFile(file) {
  return isBackendFile(file) || file.startsWith("frontend/")
    || isScriptTestFile(file) || isE2eFile(file)
    || file.startsWith(".devcontainer/") || /\.mdx?$/i.test(file);
}

function isFullCiFile(file) {
  return file.startsWith(".github/workflows/")
    || file.startsWith(".github/actions/")
    || file.startsWith(".github/scripts/ci-")
    || file === ".pre-commit-config.yaml"
    || file === "Taskfile.yml"
    || file === ".gitignore"
    || file === "docker-compose.e2e.yml"
    || file === "docker-compose.e2e.ci.yml";
}

// Keep fixtures, browser specs, routes, shared setup and build inputs out of
// the allowlist. Extend it only when their owning suite is known to run.
function isIsolatedUnitTest(file) {
  if (/\/(?:fixtures|__fixtures__|__snapshots__|testing)\//.test(file)) return false;
  return /^backend\/tests\/(?:unit|unittests)\/(?:[\w-]+\/)*test_[\w-]+\.py$/.test(file)
    || /^frontend\/apps\/web-next\/src\/(?:components|features|lib)\/(?:[\w-]+\/)*[\w.-]+\.test\.tsx?$/.test(file);
}

function isStandaloneProbe(file) {
  return file === "frontend/apps/web-next/tests/ui-probes.spec.ts"
    || file === "frontend/apps/web-next/tests/responsive-measure.spec.ts";
}

function isIntegrationTest(file) {
  return /^backend\/tests\/integration\/(?:[\w-]+\/)*[\w-]+\.py$/.test(file);
}

// A changed Playwright test or shared fixture must run before queueing. Shared
// layout, routing and authentication can also affect every screen or user.
function requiresFullBrowser(file) {
  if (file.startsWith("e2e/") || file.startsWith("frontend/apps/web-next/tests/")) return true;
  if (/^backend\/src\/eneo\/(authentication|roles|server|sessions)\//.test(file)) return true;
  if (/^frontend\/(bun\.lock$|bunfig\.toml$|package\.json$|patches\/|packages\/ui\/)/.test(file)) return true;
  if (!isWebNextFile(file)) return false;
  const relative = file.slice("frontend/apps/web-next/".length);
  return /^[^/]+\.(?:[cm]?ts|json|html)$/.test(relative)
    || /^src\/(styles|theme|routes|features\/auth|components\/(shell|ui|astryx|providers))\//.test(relative)
    || /^src\/(main\.|routeTree\.gen|router\.|components\/providers\.|lib\/(auth\/|navigation|breakpoints\.|router\/))/.test(relative);
}

function browserScope(files) {
  const selected = new Set();
  for (const file of files) {
    if (isIsolatedUnitTest(file) || isIntegrationTest(file) || /\.mdx?$/i.test(file)) continue;
    if (requiresFullBrowser(file)) return "";
    const domain = file.match(/^(?:frontend\/apps\/web-next\/src\/features|backend\/src\/eneo)\/([^/]+)\//)?.[1];
    const area = areas.get(domain);
    if (area) selected.add(area);
    if (/^frontend\/apps\/web-next\/src\/(components\/ai-elements|lib\/chat)\//.test(file)) selected.add("chat");
  }
  return [...selected].sort().join(",") || "minimal";
}

function isBackendFile(file) {
  return file.startsWith("backend/");
}

function isShippedFrontendFile(file) {
  return file.startsWith("frontend/") && !file.startsWith("frontend/apps/docs-site/");
}

function isWebNextFile(file) {
  return file.startsWith("frontend/apps/web-next/");
}

function isSvelteAppFile(file) {
  return file.startsWith("frontend/apps/web/");
}

function isSvelteInput(file) {
  if (!isShippedFrontendFile(file) || isWebNextFile(file)) return false;
  // Only exempt known developer inputs. New workspace files, the lockfile,
  // patches and any runtime package must still exercise the shipped app.
  return !/^frontend\/[^/]+\.md$/.test(file)
    && !/^frontend\/scripts\/frontend-dev(?:\.boundary)?(?:\.test)?\.mjs$/.test(file)
    && file !== "frontend/scripts/fixtures/frontend-dev-fake-bun.mjs"
    && file !== "frontend/packages/whats-new/PLAYBOOK.md";
}

function isE2eFile(file) {
  return file.startsWith("e2e/") || file === "docker-compose.e2e.ci.yml";
}

function isSchemaFile(file) {
  return file.startsWith("frontend/packages/eneo-js/");
}

function isScriptTestFile(file) {
  return file.startsWith("scripts/") || file.startsWith(".github/scripts/")
    || /^\.agents\/skills\/[^/]+\/SKILL\.md$/.test(file)
    || /^\.claude\/skills\/eneo-[a-z0-9-]+$/.test(file);
}

function normalizeFiles(rawFiles) {
  return rawFiles
    .map((file) => file.trim().replaceAll("\\", "/"))
    .map((file) => file.replace(/^\.\//, ""))
    .filter(Boolean);
}

function allTrue() {
  return Object.fromEntries(outputNames.map((name) => [name, true]));
}

function writeOutputs(scope) {
  for (const name of outputNames) {
    console.log(`${name}=${scope[name] ? "true" : "false"}`);
  }
  console.log(`web_next_matrix=${JSON.stringify(scope.web_next_matrix)}`);
  console.log(`web_next_walk_scope=${scope.web_next_walk_scope}`);
  console.log(`web_next_probes=${scope.web_next_probes}`);
  console.log(`docker=${scope.docker}`);
  console.log(`docker_matrix=${JSON.stringify(scope.docker_matrix)}`);
  console.log(`expected_jobs=${JSON.stringify(scope.expected_jobs)}`);
}

function getArgValue(name) {
  const index = process.argv.indexOf(name);

  if (index === -1) {
    return null;
  }

  const value = process.argv[index + 1];
  if (!value || value.startsWith("--")) {
    throw new Error(`${name} requires a value`);
  }

  return value;
}
