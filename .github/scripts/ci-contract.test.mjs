import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { checkBuildMemory, readPeakRssMb } from "./ci-build-memory.mjs";
import { changedFiles, planCi } from "./ci-change-scope.mjs";
import { prFlowSpecs } from "./ci-web-next-matrix.mjs";
import { evaluateCi } from "./ci-gate.mjs";
import { CI_WORKFLOW, proves } from "./ci-publication-acceptance.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
const appFile = "frontend/apps/web/src/routes/+page.svelte";
const backendFile = "backend/src/eneo/server/main.py";
const docsFile = "frontend/apps/docs-site/src/content/contributing/index.mdx";
const skillsFile = "frontend/apps/web-next/src/features/skills/page.tsx";
const probeFile = "frontend/apps/web-next/tests/ui-probes.spec.ts";
const integrationFile = "backend/tests/integration/conftest.py";
const developPr = (...files) => planCi(files, "pull_request", { baseRef: "develop" });

const resultsFor = (plan) => Object.fromEntries(Object.entries(plan.expected_jobs)
  .map(([job, required]) => [job, { result: required ? "success" : "skipped" }]));

for (const event of ["pull_request"]) {
  test(`${event}: Svelte-only changes retain E2E and a production image build`, () => {
    const plan = planCi([appFile], event);
    assert.equal(plan.frontend, true);
    assert.equal(plan.frontend_e2e, true);
    assert.equal(plan.backend, false);
    assert.equal(plan.web_next, false);
    assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["frontend"]);
    assert.deepEqual(evaluateCi(plan.expected_jobs, resultsFor(plan)), []);
  });

  test(`${event}: backend changes test both API consumers without unrelated image builds`, () => {
    const plan = planCi([backendFile], event);
    assert.equal(plan.backend, true);
    assert.equal(plan.schema, true);
    assert.equal(plan.frontend_e2e, true);
    assert.equal(plan.web_next_e2e, true);
    assert.equal(plan.web_next, false);
    assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["backend"]);
  });

  test(`${event}: docs-only changes create no Docker runners and still require security`, () => {
    const plan = planCi([docsFile], event);
    assert.equal(plan.docker, false);
    assert.deepEqual(plan.docker_matrix, { include: [] });
    assert.equal(plan.expected_jobs.security, true);
    assert.deepEqual(evaluateCi(plan.expected_jobs, resultsFor(plan)), []);
  });
}

test("shared frontend inputs validate both apps and all application images", () => {
  for (const file of ["frontend/bun.lock", "frontend/package.json", "frontend/patches/x.patch", "frontend/packages/ui/src/styles/main.css"]) {
    const plan = planCi([file], "pull_request");
    for (const name of ["frontend_shared", "frontend", "frontend_e2e", "web_next", "web_next_e2e"]) assert.equal(plan[name], true, `${file}: ${name}`);
    assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["backend", "frontend"]);
  }
});

test("workflow, local action, scope and gate changes force full validation", () => {
  for (const file of [".github/workflows/ci.yml", ".github/actions/setup-playwright/action.yml", ".github/scripts/ci-gate.mjs", ".github/scripts/ci-web-next-e2e-legs.mjs", ".github/scripts/ci-web-next-matrix.mjs"]) {
    const plan = planCi([file], "pull_request");
    assert.equal(plan.full, true);
    assert.equal(plan.docker_matrix.include.length, 3);
  }
});

test("apt has deadlines only on its network phase and installs nothing it did not download", () => {
  const action = fs.readFileSync(path.join(root, ".github/actions/setup-playwright/action.yml"), "utf8");
  const toolRuntime = fs.readFileSync(path.join(root, ".github/workflows/tool_runtime_image.yml"), "utf8");
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  assert.match(action, /playwright install-deps --dry-run chromium/);
  assert.match(action, /"\$GITHUB_WORKSPACE\/\.github\/scripts\/ci-apt-install\.sh" "\$\{missing\[@\]\}"/);
  assert.doesNotMatch(action, /^        bun run --bun playwright install-deps chromium$/m);

  // Stubs record every apt-get call with its deadline and the mirror apt reads at that
  // moment; FAIL lists the mirrors on which update or the download fails, on which
  // update fetches no index but exits 0 (stale), and on which only another source fails (other).
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "eneo-ci-apt-"));
  try {
    const log = path.join(dir, "apt.log");
    const stub = (name, body) => fs.writeFileSync(path.join(dir, name), `#!/usr/bin/env bash\n${body}\n`, { mode: 0o755 });
    stub("sudo", '[ "$1" = tee ] && [ "$2" != "$APT_MIRRORS" ] && { cat >/dev/null; exit 0; }\nexec "$@"');
    stub("timeout", 'deadline=$2\nshift 2\nDEADLINE=$deadline exec "$@"');
    stub("apt-get", [
      'mirror=$(head -n1 "$APT_MIRRORS" | cut -f1)',
      'echo "${DEADLINE:-none} $mirror $*" >> "$APT_LOG"',
      'kind=install; [ "$2" = update ] && kind=update; [[ "$*" == *--download-only* ]] && kind=download',
      '[ $kind = update ] && [[ " $FAIL " == *" stale@$mirror "* ]] && echo "W: Failed to fetch mirror+file:/etc/apt/apt-mirrors.txt/dists/noble/InRelease  Temporary failure resolving" >&2',
      '[ $kind = update ] && [[ " $FAIL " == *" other@$mirror "* ]] && echo "W: Failed to fetch https://packages.microsoft.com/ubuntu/24.04/prod/dists/noble/InRelease  Temporary failure resolving" >&2',
      '[[ " $FAIL " != *" $kind@$mirror "* ]]',
    ].join("\n"));
    const mirrors = path.join(dir, "apt-mirrors.txt");
    const azure = "http://azure.archive.ubuntu.com/ubuntu/";
    const archive = "https://archive.ubuntu.com/ubuntu/";
    const kernel = "http://mirrors.edge.kernel.org/ubuntu/";
    const hosted = `${azure}\tpriority:1\n${archive}\tpriority:2\nhttps://security.ubuntu.com/ubuntu/\tpriority:3\n`;
    const only = (mirror) => `${mirror}\tpriority:1\n`;
    const run = (args, fail = [], mirrorList = hosted) => {
      fs.rmSync(log, { force: true });
      fs.writeFileSync(mirrors, mirrorList);
      const result = spawnSync("bash", [path.join(root, ".github/scripts/ci-apt-install.sh"), ...args], {
        encoding: "utf8", timeout: 10_000,
        env: { ...process.env, PATH: `${dir}:${process.env.PATH}`, APT_LOG: log, APT_MIRRORS: mirrors, FAIL: fail.join(" ") },
      });
      const calls = fs.existsSync(log) ? fs.readFileSync(log, "utf8").trim().split("\n") : [];
      return { status: result.status, calls, mirrors: fs.readFileSync(mirrors, "utf8") };
    };
    const packages = ["fonts-a", "fonts-b"];
    const update = (mirror) => `60s ${mirror} -q update`;
    const download = (mirror) => `180s ${mirror} -q install -y --no-install-recommends --download-only fonts-a fonts-b`;
    const install = (mirror) => `none ${mirror} install -y -q --no-install-recommends --no-download fonts-a fonts-b`;

    assert.deepEqual(run(packages), { status: 0, calls: [update(azure), download(azure), install(azure)], mirrors: hosted });
    // Update exits 0 when it fetched no index ("ignored, or old ones used", run 43049732281);
    // that mirror gets no download, and the next one fetches its own index first.
    assert.deepEqual(run(packages, [`stale@${azure}`]), {
      status: 0, calls: [update(azure), update(archive), download(archive), install(archive)], mirrors: only(archive),
    });
    // A failure in another source (packages.microsoft.com) leaves the Ubuntu mirror in use.
    assert.deepEqual(run(packages, [`other@${azure}`]), {
      status: 0, calls: [update(azure), download(azure), install(azure)], mirrors: hosted,
    });
    // A failed download also moves apt to the next mirror, which fetches its own index.
    assert.deepEqual(run(packages, [`download@${azure}`]), {
      status: 0, calls: [update(azure), download(azure), update(archive), download(archive), install(archive)], mirrors: only(archive),
    });
    // A mirror whose index cannot be fetched gets no download; the third mirror installs.
    assert.deepEqual(run(packages, [`download@${azure}`, `update@${archive}`]), {
      status: 0, calls: [update(azure), download(azure), update(archive), update(kernel), download(kernel), install(kernel)], mirrors: only(kernel),
    });
    // Three failed attempts use three different mirrors and never start dpkg.
    assert.deepEqual(run(packages, [`download@${azure}`, `download@${archive}`, `download@${kernel}`]), {
      status: 1, calls: [update(azure), download(azure), update(archive), download(archive), update(kernel), download(kernel)], mirrors: only(kernel),
    });
    // A runner without the Azure mirror (an AWS-hosted one) starts on its own list and
    // keeps the same fixed order, so archive.ubuntu.com is tried twice.
    const aws = hosted.split("\n").slice(1).join("\n");
    assert.deepEqual(run(packages, [`download@${archive}`], aws), {
      status: 0, calls: [update(archive), download(archive), update(archive), download(archive), update(kernel), download(kernel), install(kernel)], mirrors: only(kernel),
    });
    assert.deepEqual(run([]), { status: 0, calls: [], mirrors: hosted });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
  // The PDF sidecar's libraries come through the same mirror fallback (run 43049725075).
  assert.match(toolRuntime, /"\$GITHUB_WORKSPACE\/\.github\/scripts\/ci-apt-install\.sh" \\\n +libpango-1\.0-0 /);
  assert.doesNotMatch(toolRuntime, /apt-get/);
  // ...and a change to the script runs that workflow on the pull request.
  assert.match(toolRuntime, /^    paths: \[.*'\.github\/scripts\/ci-apt-install\.sh'.*\]$/m);

  // The three bounded attempts (13.5 min at worst) still leave each Playwright job its time.
  const jobs = workflow.split("\njobs:\n")[1].split(/\n(?=  [a-z][a-z0-9-]*:\n)/)
    .filter((block) => block.includes("uses: ./.github/actions/setup-playwright"));
  assert.ok(jobs.length > 0);
  for (const block of jobs) {
    const limit = Number(block.match(/^    timeout-minutes: (\d+)$/m)?.[1]);
    assert.ok(limit >= 30, `${block.match(/^  ([a-z0-9-]+):/)[1]}: ${limit} min`);
  }
});

test("both E2E jobs free disk before building their stack", () => {
  // AWS-hosted runners ran out of space during the stack build (jobs 125460893789, 125544852231).
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  for (const [name, next] of [["frontend-e2e", "frontend-web-next-e2e"], ["frontend-web-next-e2e", "schema-drift"]]) {
    const job = workflow.split(`\n  ${name}:\n`)[1].split(`\n  ${next}:\n`)[0];
    const guard = job.indexOf("uses: ./.github/actions/free-disk");
    assert.ok(guard > job.indexOf("- name: Checkout"), name);
    assert.ok(guard < job.indexOf("- name: Start isolated E2E stack in the background"), name);
  }
});

test("E2E stacks keep their network inside their compose project", () => {
  // A fixed network name let stacks started side by side with their own -p resolve each other's e2e-db and e2e-redis.
  for (const file of ["docker-compose.e2e.yml", "docker-compose.e2e.ci.yml"]) {
    const networks = fs.readFileSync(path.join(root, file), "utf8").split("\nnetworks:\n")[1].split(/\n(?=\S)/)[0];
    assert.match(networks, /^ {2}e2e: \{\}$/m, file);
    assert.doesNotMatch(networks, /^ +name:/m, file);
  }
});

test("the Svelte build is checked against a memory budget below its heap limit", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const stepBody = (name) => workflow.split(`- name: ${name}\n`)[1]?.split(/\n      - name: /)[0];
  const build = stepBody("Build web app for E2E");
  const check = stepBody("Check build memory budget");
  const heapMb = Number(build?.match(/--max-old-space-size=(\d+)/)?.[1]);
  const budgetMb = Number(check?.match(/BUILD_MEMORY_BUDGET_MB: "(\d+)"/)?.[1]);
  assert.ok(budgetMb > 0 && budgetMb < heapMb, `budget ${budgetMb} MB, heap ${heapMb} MB`);
  const report = build.match(/\/usr\/bin\/time -v -o "([^"]+)"/)?.[1];
  assert.ok(report && check.includes(`node .github/scripts/ci-build-memory.mjs "${report}"`));
  assert.ok(workflow.indexOf("- name: Check build memory budget") > workflow.indexOf("- name: Build web app for E2E"));
});

test("web-next runs all browser cases on FastAPI and has no Next runtime job", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const job = workflow.split("\n  frontend-web-next-e2e:\n")[1].split("\n  schema-drift:\n")[0];
  const step = (name) => job.split(`- name: ${name}\n`)[1]?.split(/\n      - name: /)[0];
  assert.doesNotMatch(job, /next start|next-web-next|SESSION_SECRET|\.next\/cache/);
  const native = step("Run E2E and accessibility tests");
  const upload = step("Run the native knowledge upload test");
  const worker = step("Start and check the knowledge upload worker");
  // Complementary selections cover every case without starting the worker before queued-result tests.
  assert.deepEqual([...job.matchAll(/^        run: (bun run test:e2e.*)$/gm)].map((match) => match[1]), [
    'bun run test:e2e --grep "$E2E_GREP" --grep-invert "$E2E_GREP_INVERT"',
    "bun run test:e2e --grep '@upload-worker' --output test-results/upload-worker",
  ]);
  assert.ok(native?.includes("E2E_GREP: ${{ matrix.grep }}\n"));
  assert.ok(native.includes("E2E_GREP_INVERT: ${{ matrix.grep_invert }}\n"));
  for (const body of [native, upload]) {
    assert.match(body ?? "", /E2E_BASE_URL: http:\/\/localhost:8124/);
    assert.match(body, /working-directory: frontend\/apps\/web-next/);
  }
  for (const body of [native, worker, upload]) {
    assert.equal(typeof body, "string");
    assert.doesNotMatch(body, /^        continue-on-error:/m, "test phases require preceding success");
  }
  assert.doesNotMatch(native, /^        if:/m, "test phases require preceding success");
  // A condition without a status function implies success(), so the worker phases still require it.
  for (const body of [worker, upload]) {
    assert.deepEqual(body.match(/^        if: .*$/gm), ["        if: matrix.upload_worker"]);
  }
  // The job and the Playwright listing share one schedule. The full plan
  // is also used on changes to CI itself and on merge candidates.
  assert.match(job, /^    strategy:\n      fail-fast: false\n      matrix: \$\{\{ fromJSON\(needs\.changes\.outputs\.web_next_matrix\) \}\}$/m);
  const legs = planCi([], "merge_group").web_next_matrix.include;
  assert.equal(legs.length, 8);
  assert.equal(new Set(legs.map(({ leg }) => leg)).size, legs.length, "artifact names are unique");
  assert.equal(legs.filter(({ upload_worker }) => upload_worker).length, 1, "the upload case runs once");
  const walks = legs.filter(({ grep }) => grep.startsWith("@"));
  const files = legs.filter(({ grep }) => grep !== "." && !grep.startsWith("@"));
  const rest = legs.filter(({ grep }) => grep === ".");
  assert.equal(rest.length, 1);
  for (const { grep_invert } of walks) assert.equal(grep_invert, "@upload-worker");
  assert.equal(rest[0].grep_invert, ["@upload-worker", ...legs.filter(({ grep }) => grep !== ".").map(({ grep }) => grep)].join("|"));
  // A walk leg may also own short specs. Check its tags independently of
  // the file expressions, which may themselves contain alternatives.
  const cells = walks.flatMap(({ grep }) => grep.split("|").filter((cell) => cell.startsWith("@")));
  assert.equal(new Set(cells).size, cells.length, "each cell runs in one leg");
  const parsed = cells.map((cell) => cell.match(/^(@[a-z0-9-]+)(?: @([a-z]+))?$/));
  assert.ok(parsed.every(Boolean), cells.join("|"));
  const tags = [...new Set(parsed.map(([, tag]) => tag))];
  const unit = workflow.split("\n  frontend-web-next:\n")[1].split("\n  frontend-web-next-tests:\n")[0];
  assert.match(unit, /^        run: node \.\.\/\.github\/scripts\/ci-web-next-e2e-legs\.mjs$/m);
  const testsDir = path.join(root, "frontend/apps/web-next/tests");
  const specs = fs.readdirSync(testsDir).filter((file) => file.endsWith(".spec.ts"))
    .map((file) => [file, fs.readFileSync(path.join(testsDir, file), "utf8")]);
  // Playwright matches --grep, case-insensitively, against the title path, which holds the
  // spec's file name between spaces.
  const selects = (grep, file) => new RegExp(grep, "i").test(` smoke ${file} `);
  // A tag or file pattern that selects nothing would quietly move its walk into the rest leg.
  for (const tag of tags) assert.ok(specs.some(([, source]) => source.includes(`"${tag}"`)), tag);
  for (const { leg, grep } of files) assert.ok(specs.some(([file]) => selects(grep, file)), leg);
  // A whole-route walk (a test limit of ten minutes or more) must not land in the rest leg.
  for (const [file, source] of specs) {
    const limits = [...source.matchAll(/test\.setTimeout\(([\d_]+)( \* 60_000)?\)/g)]
      .map(([, value, minutes]) => Number(value.replaceAll("_", "")) * (minutes ? 60_000 : 1));
    if (limits.some((ms) => ms >= 10 * 60_000)) {
      const led = tags.some((tag) => source.includes(`"${tag}"`)) || files.some(({ grep }) => selects(grep, file));
      assert.ok(led, `${file}: a route walk outside the walk and file legs`);
    }
  }
  const workerIndex = job.indexOf("- name: Start and check the knowledge upload worker");
  assert.ok(workerIndex > job.indexOf("- name: Run E2E and accessibility tests"));
  assert.ok(workerIndex < job.indexOf("- name: Run the native knowledge upload test"));
  assert.match(worker, /e2e-backend sh -c 'exec \/app\/\.venv\/bin\/worker/);
  assert.match(worker, /e2e-backend \/app\/\.venv\/bin\/worker --check; then\n\s+exit 0/);
  assert.match(worker, /done\n\s+exit 1/);
  assert.match(upload, /PLAYWRIGHT_HTML_OUTPUT_DIR: playwright-report\/upload-worker/);
  const report = step("Upload Playwright report") ?? "";
  assert.ok(report.includes("name: playwright-report-web-next-${{ matrix.leg }}\n"));
  for (const directory of ["playwright-report", "test-results", "playwright-report-fastapi", "test-results-fastapi"]) {
    assert.ok(report.includes(`frontend/apps/web-next/${directory}\n`), directory);
  }
  assert.ok(report.includes("if: ${{ !cancelled() }}"));
  const stop = step("Stop E2E stack") ?? "";
  assert.ok(stop.includes("if: ${{ always() }}"));
  assert.match(stop, /docker compose .* down -v/);
  const assets = job.indexOf("- name: Copy browser asset map from the running backend");
  assert.ok(assets > job.indexOf("- name: Wait for the E2E stack"));
  assert.ok(assets < job.indexOf("- name: Run E2E and accessibility tests"));
  assert.match(job.slice(assets), /e2e-backend:\/app\/web-bundle-report.json frontend\/apps\/web-next\/node_modules\/\.cache\/vite-bundle-report.json/);
  // Production images and the web-next stack build the Vite app; the Svelte stack, which never serves it, does not.
  const dockerfile = fs.readFileSync(path.join(root, "backend/Dockerfile"), "utf8");
  assert.match(dockerfile, /^ARG WEB_APP_STAGE=web-build$/m);
  assert.match(dockerfile, /^FROM \$\{WEB_APP_STAGE\} AS web-app$/m);
  assert.match(dockerfile, /COPY --from=web-app .*\/vite-bundle-report.json \/app\/web-bundle-report.json/);
  const compose = (file) => fs.readFileSync(path.join(root, file), "utf8");
  assert.match(compose("docker-compose.e2e.ci.yml"), /^ {8}WEB_APP_STAGE: no-web-app$/m);
  assert.match(compose("docker-compose.e2e.web-app.yml"), /^ {8}WEB_APP_STAGE: web-build$/m);
});

test("web-next requires lint, type checking and Vitest independently", () => {
  for (const job of ["frontend-web-next-lint", "frontend-web-next", "frontend-web-next-tests"]) {
    for (const plan of [developPr(skillsFile), planCi([], "merge_group")]) {
      assert.equal(plan.expected_jobs[job], true, job);
      for (const result of ["skipped", "failure", "cancelled", "missing"]) {
        const needs = resultsFor(plan);
        if (result === "missing") delete needs[job];
        else needs[job].result = result;
        assert.ok(evaluateCi(plan.expected_jobs, needs).some((error) => error.startsWith(job + ":")), job + ": " + result);
      }
    }
    assert.equal(developPr(appFile).expected_jobs[job], false, job);
  }
});

test("web-next lint and type checking can start together after scope detection", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const block = (name) => workflow.split(`\n  ${name}:\n`)[1]?.split(/\n  [a-z][a-z0-9-]*:\n/)[0] ?? "";
  const lint = block("frontend-web-next-lint");
  const types = block("frontend-web-next");
  for (const job of [lint, types]) {
    assert.match(job, /^    needs: changes$/m);
    assert.match(job, /working-directory: frontend\n/);
    assert.ok(job.includes("uses: ./.github/actions/setup-frontend"));
    assert.doesNotMatch(job, /continue-on-error/);
  }
  const command = "bun run --filter '@eneo/web-next' ";
  assert.ok(lint.includes(command + "lint"));
  assert.ok(!types.includes(command + "lint"));
  assert.ok(!lint.includes(command + "check"));
  const drift = types.indexOf(command + "routes:generate && git diff --exit-code -- apps/web-next/src/routeTree.gen.ts");
  const check = types.indexOf(command + "check");
  assert.ok(drift >= 0 && check > drift, "reject route drift before type checking");
  assert.ok(types.indexOf("node ../.github/scripts/ci-web-next-e2e-legs.mjs") > check);
});

test("publications running side by side never cancel or replace each other's work", () => {
  const read = (file) => fs.readFileSync(path.join(root, ".github/workflows", file), "utf8");
  // Called by image publication, CI carries the caller's workflow name and belongs to that run.
  const ci = read("ci.yml").split("\nconcurrency:\n")[1].split("\n\n")[0];
  assert.equal(ci, [
    "  group: ${{ github.workflow == 'CI' && format('CI-{0}', github.event.pull_request.number || github.ref) || format('{0}-checks-{1}', github.workflow, github.run_id) }}",
    "  cancel-in-progress: ${{ github.workflow == 'CI' }}",
  ].join("\n"));
  // The user-facing check cancels only an older run of the same pull request.
  const userFacing = read("user-facing.yml").split("\nconcurrency:\n")[1].split("\n\n")[0];
  assert.equal(userFacing, [
    "  group: ${{ github.event_name == 'pull_request' && format('user-facing-{0}-{1}', github.workflow, github.event.pull_request.number) || format('user-facing-{0}-{1}', github.workflow, github.run_id) }}",
    "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
  ].join("\n"));
  // One tool-runtime publisher per version, and a waiting one is never replaced.
  const runtime = read("tool_runtime_image.yml").split("\n  image:\n")[1].split("\n    permissions:")[0];
  assert.match(runtime, /^      group: eneo-image-tool-runtime-\$\{\{ needs\.test\.outputs\.publish == 'true' && needs\.test\.outputs\.version \|\| github\.run_id \}\}\n      queue: max\n      cancel-in-progress: false$/m);
});

test("publication reuses CI only through a full-suite receipt from the merge queue on that commit", () => {
  const repository = "eneo-ai/eneo";
  const sha = "a".repeat(40);
  const run = {
    id: 7, run_attempt: 2, event: "merge_group", path: CI_WORKFLOW, head_sha: sha,
    repository: { full_name: repository }, head_repository: { full_name: repository },
    status: "completed", conclusion: "success",
  };
  const receipt = {
    schema: 1, sha, repository, workflow: `${repository}/${CI_WORKFLOW}@refs/heads/gh-readonly-queue/develop/pr-1-x`,
    event: "merge_group", run_id: 7, run_attempt: 2, scope: "full",
  };
  assert.equal(proves(run, receipt, { sha, repository }), true);
  for (const [field, value] of [
    ["event", "pull_request"], ["path", ".github/workflows/other.yml"], ["head_sha", "b".repeat(40)],
    ["repository", { full_name: "fork/eneo" }], ["head_repository", { full_name: "fork/eneo" }],
    ["status", "in_progress"], ["conclusion", "failure"],
  ]) assert.equal(proves({ ...run, [field]: value }, receipt, { sha, repository }), false, `run ${field}`);
  for (const [field, value] of [
    ["schema", 2], ["sha", "b".repeat(40)], ["repository", "fork/eneo"], ["event", "push"],
    ["workflow", `${repository}/.github/workflows/build_and_push_images.yml@refs/heads/develop`],
    ["run_id", 8], ["run_attempt", 1], ["scope", "scoped"],
  ]) assert.equal(proves(run, { ...receipt, [field]: value }, { sha, repository }), false, `receipt ${field}`);
  assert.equal(proves(run, undefined, { sha, repository }), false);

  // CI writes the receipt only after its gate passed, from the scope the run planned.
  const ci = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const gate = ci.slice(ci.indexOf("\n  ci:\n"));
  assert.ok(gate.indexOf("run: node .github/scripts/ci-gate.mjs") < gate.indexOf("- name: Write the validation receipt"));
  assert.match(gate, /FULL: \$\{\{ needs\.changes\.outputs\.full \}\}/);
  // Only merge-queue runs write one: elsewhere an artifact-service failure must not fail CI.
  for (const name of ["Write the validation receipt", "Keep the validation receipt"]) {
    assert.match(gate.split(`- name: ${name}\n`)[1], /^        if: github\.event_name == 'merge_group'\n/, name);
  }
  assert.match(gate, /name: ci-receipt\n {10}path: ci-receipt\.json\n {10}retention-days: 14\n {10}overwrite: true/);

  const workflow = fs.readFileSync(path.join(root, ".github/workflows/build_and_push_images.yml"), "utf8");
  const job = (name) => workflow.split(`\n  ${name}:\n`)[1].split(/\n  [a-z-]+:\n/)[0];
  assert.match(job("acceptance"), /^    permissions:\n      actions: read\n      contents: read\n/m);
  assert.match(job("checks"), /^    needs: \[release, acceptance\]\n    if: needs\.acceptance\.outputs\.reuse != 'true'\n    uses: \.\/\.github\/workflows\/ci\.yml$/m);
  assert.match(job("security"), /^    if: needs\.acceptance\.outputs\.reuse == 'true'\n    uses: \.\/\.github\/workflows\/security\.yml$/m);
  assert.ok(job("accepted").includes(`[[ "$CHECKS" == success || ( "$REUSE" == true && "$CHECKS" == skipped && "$SECURITY" == success ) ]]`));
  assert.match(job("bundle"), /^    needs: \[release, accepted, /m);
  // One of checks and security is always skipped: without their own status checks the
  // jobs after accepted would be skipped with it.
  assert.ok(job("bundle").includes("&& needs.accepted.result == 'success'"));
  assert.match(job("bundle"), /\$\{\{ !cancelled\(\)/);
  assert.match(job("release-sbom"), /^    if: \$\{\{ !cancelled\(\) && needs\.bundle\.result == 'success' && startsWith\(github\.ref, 'refs\/tags\/v'\) \}\}$/m);
});

test("publication moves aliases only from its bundle, under the release controller's lock", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/build_and_push_images.yml"), "utf8");
  const job = (name) => workflow.split(`\n  ${name}:\n`)[1].split(/\n  [a-z-]+:\n/)[0];
  assert.doesNotMatch(job("bundle"), /release_bundle\.py promote|packages: write/);
  const promote = job("promote");
  assert.match(promote, /^    needs: \[release, verify, bundle, release-sbom\]$/m);
  const lock = "    concurrency:\n      group: eneo-release-lifecycle\n      queue: max\n      cancel-in-progress: false\n";
  assert.ok(promote.includes(lock));
  // The controller takes the same lock on its job, so skipped completions never queue in it.
  const release = fs.readFileSync(path.join(root, ".github/workflows/release.yml"), "utf8");
  assert.doesNotMatch(release, /^concurrency:/m);
  assert.ok(release.split("\n  reconcile:\n")[1].includes(lock));
  assert.match(promote, /^    permissions:\n      contents: read\n      packages: write\n    steps:$/m);
  // A final release moves latest after its SBOM; develop and branches, whose SBOM job is skipped, still move.
  assert.ok(promote.includes("needs.release-sbom.result == 'success'"));
  assert.ok(promote.includes("(needs.release-sbom.result == 'skipped' && !startsWith(github.ref, 'refs/tags/'))"));
  assert.match(promote, /^        if: needs\.release\.outputs\.managed != 'true'\n        run: python3 scripts\/release_bundle\.py promote --bundle release-bundle\/release\.json$/m);
  assert.equal(workflow.match(/release_bundle\.py promote/g).length, 1);
});

test("publication serializes a version's writes by that version, and nothing else", () => {
  const read = (file) => fs.readFileSync(path.join(root, ".github/workflows", file), "utf8");
  const workflow = read("build_and_push_images.yml");
  assert.doesNotMatch(workflow, /^concurrency:/m);
  const lock = (group) => `    concurrency:\n      group: ${group}\n      queue: max\n      cancel-in-progress: false\n`;
  assert.ok(read("application_image.yml").includes(lock("eneo-image-${{ inputs.component }}-${{ inputs.version }}")));
  assert.ok(workflow.split("\n  bundle:\n")[1].includes(lock("eneo-bundle-${{ needs.release.outputs.version }}")));
  // The tag's SBOM publisher queues too: a waiting retry is never replaced.
  assert.match(read("release_sbom.yml"), /^concurrency:\n  group: eneo-release-sbom-\$\{\{ inputs\.tag \}\}\n  queue: max\n  cancel-in-progress: false$/m);
});

test("publication's CI skips only the backend and frontend dry-run builds it publishes itself", () => {
  const plan = planCi([], "push", { publication: true });
  assert.equal(plan.full, true);
  assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["devcontainer"]);
  assert.equal(plan.expected_jobs["docker-builds"], true);
  assert.equal(planCi([], "push").docker_matrix.include.length, 3);
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/build_and_push_images.yml"), "utf8");
  assert.match(workflow.split("\n  checks:\n")[1].split(/\n  [a-z-]+:\n/)[0], /^    with:\n(?:      #.*\n)*      publication: true$/m);
  assert.match(fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8"), /CI_PUBLICATION: \$\{\{ inputs\.publication \}\}/);
});

test("the frontend image builds beside the backend, with its release version and no cache export", () => {
  const publication = fs.readFileSync(path.join(root, ".github/workflows/build_and_push_images.yml"), "utf8");
  assert.match(publication.split("\n  frontend:\n")[1], /^    needs: release\n/);
  const image = fs.readFileSync(path.join(root, ".github/workflows/application_image.yml"), "utf8");
  assert.doesNotMatch(image, /backend_digest|sync-frontend-with-backend/);
  assert.match(image, /sudo fallocate -l 6G \/mnt\/eneo-frontend\.swap/);
  assert.match(image, /test "\$\(jq -r \.version frontend\/apps\/web\/package\.json\)" = "\$VERSION"/);
  assert.match(image, /cache-to: \$\{\{ inputs\.component != 'frontend' && /);
  // The bundle is published only after acceptance; verifying it does not wait for that.
  assert.match(publication.split("\n  verify:\n")[1], /^    needs: \[release, backend, frontend, tool-runtime\]\n/);
  assert.match(publication.split("\n  bundle:\n")[1], /^    needs: \[release, accepted, verify\]\n/);
  // The bundle files cross jobs as an artifact: bundle and promote use them only if they
  // are the files verify checked.
  assert.match(publication.split("\n  verify:\n")[1], /^    outputs:\n      sums: \$\{\{ steps\.bundle\.outputs\.sums \}\}$/m);
  const check = "          test \"$(ls -A | sort | tr '\\n' ' ')\" = \"release.env release.json \"\n          base64 -d <<<\"$SUMS\" | sha256sum -c -\n";
  // Only those two files are uploaded, attested and published.
  assert.doesNotMatch(publication, /release-bundle\/\*|path: release-bundle\/\n/);
  assert.match(publication, /subject-path: release-bundle\/release\.json,release-bundle\/release\.env$/m);
  for (const name of ["bundle", "promote"]) {
    const block = publication.split(`\n  ${name}:\n`)[1].split(/\n  [a-z-]+:\n/)[0];
    assert.ok(block.indexOf(check) > 0, name);
    assert.ok(block.indexOf(check) < block.indexOf(name === "bundle" ? "Attest the complete bundle" : "release_bundle.py promote"), name);
  }
  assert.ok(publication.split("\n  bundle:\n")[1].includes("&& needs.verify.result == 'success'"));
});

test("the bundle check passes only the two files verify checked, unchanged", () => {
  const publication = fs.readFileSync(path.join(root, ".github/workflows/build_and_push_images.yml"), "utf8");
  const script = publication.split("\n  bundle:\n")[1].split("- name: Check the bundle is the one verify checked\n")[1]
    .split("\n        run: |\n")[1].split(/\n      - /)[0].replace(/^ {10}/gm, "");
  const files = { "release.json": "{\"version\": \"1\"}\n", "release.env": "ENEO_VERSION=1\n" };
  const sums = Buffer.from(Object.entries(files)
    .map(([name, content]) => `${crypto.createHash("sha256").update(content).digest("hex")}  ${name}\n`).join("")).toString("base64");
  const check = (change) => {
    const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "eneo-bundle-check-"));
    try {
      fs.mkdirSync(path.join(cwd, "release-bundle"));
      for (const [name, content] of Object.entries(files)) fs.writeFileSync(path.join(cwd, "release-bundle", name), content);
      change(path.join(cwd, "release-bundle"));
      return spawnSync("bash", ["-e", "-c", script], { cwd, env: { ...process.env, SUMS: sums }, encoding: "utf8" }).status;
    } finally {
      fs.rmSync(cwd, { recursive: true, force: true });
    }
  };
  assert.equal(check(() => {}), 0);
  assert.notEqual(check((dir) => fs.appendFileSync(path.join(dir, "release.json"), " ")), 0);
  assert.notEqual(check((dir) => fs.writeFileSync(path.join(dir, "payload.sh"), "exit 0\n")), 0);
  assert.notEqual(check((dir) => fs.rmSync(path.join(dir, "release.env"))), 0);
});

test("only develop pushes save the package download cache", () => {
  // Pull request and merge-queue refs saved their own ~610 MB copy that no other ref could restore.
  const action = fs.readFileSync(path.join(root, ".github/actions/setup-frontend/action.yml"), "utf8");
  const step = (name) => action.split(`- name: ${name}\n`)[1]?.split(/\n    - /)[0] ?? "";
  const restore = step("Restore the package download cache");
  const save = step("Save the package download cache");
  assert.doesNotMatch(action, /uses: actions\/cache@/);
  assert.match(restore, /^      id: bun-cache$/m);
  assert.match(restore, /^      uses: actions\/cache\/restore@[0-9a-f]{40} # v4$/m);
  assert.match(restore, /^        restore-keys: bun-/m);
  assert.equal(save.match(/^      if: (.*)$/m)?.[1],
    "github.event_name == 'push' && github.ref == 'refs/heads/develop' && steps.bun-cache.outputs.cache-hit != 'true'");
  assert.match(save, /^      uses: actions\/cache\/save@[0-9a-f]{40} # v4$/m);
  assert.match(save, /^        key: \$\{\{ steps\.bun-cache\.outputs\.cache-primary-key \}\}$/m);
  const cachePath = (body) => body.match(/^        path: (.*)$/m)?.[1];
  assert.equal(cachePath(save), cachePath(restore));
  const order = ["Restore the package download cache", "Install locked workspace dependencies", "Save the package download cache"]
    .map((name) => action.indexOf(`- name: ${name}\n`));
  assert.ok(order.every((index, i) => index > (order[i - 1] ?? -1)), String(order));
});

test("the migrations leg runs every migration_isolation test file exactly once", () => {
  // A round trip that only a hand-written list ran never ran once nobody added it to the list.
  // Discovery over all of tests/ finds a marked file in any directory and under either name pattern.
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const step = (name) => workflow.split(`- name: ${name}\n`)[1]?.split(/\n      - name: /)[0] ?? "";
  const roundTrips = step("Verify migration round trips");
  const fileIcon = step("Verify File/Icon upgrade and optional cleanup on PostgreSQL 13");
  assert.match(roundTrips, /^        if: matrix\.suite == 'migrations'$/m);
  assert.match(roundTrips, /--collect-only -m migration_isolation tests \\$/m);
  // One process per module, four at a time: modules that share the session database start from
  // a fresh schema, and a failure in one fails the step without stopping the others.
  assert.match(roundTrips, /xargs -P 4 -I '\{\}' bash -c '$/m);
  assert.match(roundTrips, /^\s+timeout .* uv run pytest -q -m migration_isolation "\$1" >"\$log" 2>&1$/m);
  assert.match(roundTrips, /^\s+echo "=== \$1: exit \$status/m);
  // The step's own exit, outside xargs: it alone fails the step once the sampler is stopped.
  assert.match(roundTrips, /' _ '\{\}' \|\| status=\$\?$/m);
  assert.match(roundTrips, /^ {10}exit "\$status"$/m);
  assert.match(roundTrips, /^\s+flock 9$/m);
  const ignored = [...roundTrips.matchAll(/--ignore=(\S+)/g)].map(([, file]) => file);
  const dedicated = [...fileIcon.matchAll(/(tests\/integration\/\S+\.py)/g)].map(([, file]) => file);
  assert.ok(ignored.length > 0);
  assert.deepEqual([...ignored].sort(), [...new Set(dedicated)].sort(), "ignored files run in the File/Icon step");
});

test("the memory check passes within budget and fails above it or without a measurement", () => {
  const report = (kb) => `\tCommand being timed: "bun run build"\n\tMaximum resident set size (kbytes): ${kb}\n\tExit status: 0\n`;
  assert.equal(readPeakRssMb(report(6_291_456)), 6144);
  assert.equal(checkBuildMemory(6144, 7680).ok, true);
  assert.equal(checkBuildMemory(7681, 7680).ok, false);
  assert.throws(() => readPeakRssMb("\tExit status: 0\n"));
  assert.throws(() => checkBuildMemory(6144, Number(undefined)));

  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "eneo-ci-memory-"));
  try {
    const summary = path.join(dir, "summary.md");
    const run = (file) => spawnSync(process.execPath, [path.join(root, ".github/scripts/ci-build-memory.mjs"), file], {
      encoding: "utf8", timeout: 5_000,
      env: { ...process.env, BUILD_MEMORY_BUDGET_MB: "7680", GITHUB_STEP_SUMMARY: summary },
    });
    const within = path.join(dir, "within.txt");
    const over = path.join(dir, "over.txt");
    fs.writeFileSync(within, report(6_291_456));
    // A successful build of 2026-10-26 that was close to crashing.
    fs.writeFileSync(over, report(9_752_000));
    assert.equal(run(within).status, 0);
    assert.match(fs.readFileSync(summary, "utf8"), /peak 6\.00 GB of a 7\.50 GB budget/);
    const failed = run(over);
    assert.equal(failed.status, 1);
    assert.match(failed.stderr, /::error::Svelte production build: peak 9\.30 GB/);
    assert.equal(run(path.join(dir, "missing.txt")).status, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("ci.yml can be run by hand on an integration branch", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  assert.ok(workflow.split("\njobs:\n")[0].includes("\n  workflow_dispatch:\n"));
});

test("push, tag and manual callers keep full validation even with only docs changed", () => {
  for (const event of ["push", "workflow_dispatch", "workflow_call", "unknown"]) {
    const plan = planCi([docsFile], event);
    assert.equal(plan.full, true);
    assert.equal(plan.docker_matrix.include.length, 3);
  }
});

test("a combined candidate includes requirements from every changed area", () => {
  const plan = planCi([backendFile, appFile], "pull_request");
  assert.equal(plan.backend, true);
  assert.equal(plan.frontend, true);
  assert.equal(plan.web_next_e2e, true);
  assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["backend", "frontend"]);
});

test("empty diffs run the full suite", () => {
  assert.equal(planCi([], "pull_request").full, true);
});

test("unmapped runtime and root configuration paths run the full suite", () => {
  for (const file of ["new-service/main.py", ".env.example", "docker-compose.yml"]) {
    assert.equal(planCi([file], "pull_request").full, true, file);
  }
});

test("the release-notes check runs on every change, in the scope job", () => {
  // It reads the Svelte app, web-next and the backend's legacy-page map: a job
  // scoped to one app would let a change in another break the next release.
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const jobs = workflow.split("\njobs:\n")[1].split(/\n(?=  [a-z][a-z0-9-]*:\n)/);
  const owners = jobs.filter((job) => job.includes("scripts/check_whats_new.py"));
  assert.equal(owners.length, 1);
  assert.match(owners[0], /^  changes:\n/);
  const step = owners[0].split("- name: Check What's new release notes\n")[1].split(/\n      - name: /)[0];
  assert.doesNotMatch(step, /\n        if:/);
});

test("project skills and their links run tooling checks without application builds", () => {
  for (const file of [".agents/skills/eneo-testing/SKILL.md", ".claude/skills/eneo-testing"]) {
    const plan = planCi([file], "pull_request");
    assert.equal(plan.scripts, true, file);
    assert.equal(plan.docker, false, file);
  }
  assert.equal(planCi([".agents/skills/eneo-testing/run.sh"], "pull_request").full, true);
});

test("contract inputs select their consumers and developer tooling", () => {
  const cases = [
    ["backend/src/eneo/roles/permissions.py", ["backend", "scripts", "route_metadata"]],
    ["scripts/backend_test_shard.py", ["backend", "scripts"]],
    ["scripts/check_whats_new.py", ["scripts"]],
    ["frontend/packages/whats-new/version-order.cases.json", ["backend", "frontend", "scripts"]],
    ["frontend/apps/web-next/src/lib/auth/safe-next.cases.json", ["backend", "web_next", "web_next_e2e"]],
    ["frontend/packages/whats-new/releases.schema.json", ["backend", "frontend", "scripts"]],
    ["frontend/packages/eneo-js/src/types/schema.d.ts", ["schema", "frontend", "web_next"]],
    [".github/scripts/project-intake.mjs", ["scripts"]],
    ["e2e/mock_model_server.py", ["frontend_e2e", "web_next_e2e"]],
    [".devcontainer/Dockerfile", ["docker_devcontainer"]],
  ];
  for (const [file, required] of cases) {
    const plan = planCi([file], "pull_request");
    for (const name of required) assert.equal(plan[name], true, `${file}: ${name}`);
  }
  assert.equal(planCi([backendFile], "pull_request").scripts, false);
});

test("shared tooling runs independently of Svelte and failure still blocks the PR", () => {
  for (const file of ["frontend/scripts/frontend-dev.mjs", "frontend/TESTING.md", "frontend/packages/whats-new/PLAYBOOK.md"]) {
    const plan = planCi([file], "pull_request");
    assert.equal(plan.expected_jobs["frontend-shared"], true, file);
    assert.equal(plan.frontend, false, file);
    assert.equal(plan.frontend_e2e, false, file);
    assert.equal(plan.docker_frontend, false, file);
    assert.equal(plan.web_next, true, file);
    const needs = resultsFor(plan);
    needs["frontend-shared"].result = "skipped";
    assert.ok(evaluateCi(plan.expected_jobs, needs).length, file);
  }
});

test("React features with release notes keep Svelte component coverage without its image or stack", () => {
  const files = ["frontend/apps/web-next/src/main.tsx", "frontend/packages/whats-new/releases.json"];
  const plan = planCi(files, "pull_request");
  assert.equal(plan.frontend_shared, true);
  assert.equal(plan.frontend, true);
  assert.equal(plan.frontend_e2e, false);
  assert.equal(plan.web_next_e2e, true);
  assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["backend"]);
  for (const extra of [appFile, "frontend/packages/whats-new/src/index.js", "frontend/new-config.ts", "frontend/bun.lock"]) {
    const mixed = planCi([...files, extra], "pull_request");
    assert.equal(mixed.frontend_e2e, true, extra);
    assert.equal(mixed.docker_frontend, true, extra);
  }
  for (const event of ["merge_group", "push", "workflow_dispatch", "workflow_call"]) {
    const full = planCi(files, event);
    assert.equal(full.frontend_e2e, true, event);
    assert.equal(full.docker_frontend, true, event);
    assert.equal(full.frontend_shared, true, event);
  }
});

test("test-only backend inputs keep Python and React checks without starting Svelte", () => {
  for (const file of ["backend/tests/test_routes.py", "frontend/apps/web-next/src/lib/auth/safe-next.cases.json", "scripts/backend_test_shard.py"]) {
    const plan = planCi([file], "pull_request");
    assert.equal(plan.backend, true, file);
    assert.equal(plan.web_next_e2e, true, file);
    assert.equal(plan.frontend_e2e, false, file);
    for (const input of [backendFile, "e2e/mock_model_server.py"]) {
      assert.equal(planCi([file, input], "pull_request").frontend_e2e, true, input);
    }
  }
});

const reactUnit = "frontend/apps/web-next/src/features/widget/admin/widget-admin-page.test.tsx";
const pythonUnit = "backend/tests/unit/conversations/test_history.py";

test("isolated unit tests keep their owning suites and omit browser and image jobs only on PRs", () => {
  for (const files of [[pythonUnit], ["backend/tests/unittests/apps/test_run.py"], [reactUnit],
    ["frontend/apps/web-next/src/lib/auth/session.test.ts"], [pythonUnit, reactUnit]]) {
    const plan = planCi(files, "pull_request");
    const backend = files.some((file) => file.startsWith("backend/"));
    const react = files.some((file) => file.startsWith("frontend/"));
    assert.equal(plan.expected_jobs["backend-tests"], backend);
    assert.equal(plan.expected_jobs["backend-quality"], backend);
    assert.equal(plan.expected_jobs["frontend-web-next"], react);
    assert.equal(plan.expected_jobs["frontend-web-next-lint"], react);
    assert.equal(plan.expected_jobs.security, true);
    assert.equal(plan.web_next_e2e, false);
    assert.equal(plan.frontend_e2e, false);
    assert.deepEqual(plan.docker_matrix.include, []);
    assert.deepEqual(evaluateCi(plan.expected_jobs, resultsFor(plan)), []);
    for (const event of ["merge_group", "push", "workflow_dispatch", "workflow_call"]) {
      assert.deepEqual(planCi(files, event), planCi([], event));
    }
  }
});

test("production changes, fixtures, configuration and unknown inputs prevent the unit-only shortcut", () => {
  for (const extra of [
    backendFile, "backend/tests/unit/conftest.py", "backend/tests/integration/test_api.py",
    "backend/tests/unit/test_data.json", "backend/tests/unit/fixtures.py",
    "backend/tests/unit/fixtures/test_input.py", "frontend/apps/web-next/src/lib/testing/fixture.test.ts",
    "frontend/apps/web-next/src/features/widget/admin/widget-admin-page.tsx",
    "frontend/apps/web-next/src/test/setup-dom.ts", "frontend/apps/web-next/src/routes/a.test.tsx",
    "frontend/apps/web-next/tests/skills-parity.spec.ts", "frontend/apps/web-next/vitest.config.mts",
    "frontend/bun.lock", "frontend/packages/ui/button.test.ts", "unknown/input",
  ]) {
    const plan = planCi([reactUnit, pythonUnit, extra], "pull_request");
    assert.equal(plan.web_next_e2e, true, extra);
    assert.ok(plan.docker_matrix.include.some(({ image }) => image === "backend"), extra);
  }
  assert.equal(planCi([], "pull_request").full, true);
});

test("web-next-only changes do not build the Svelte app", () => {
  const plan = planCi(["frontend/apps/web-next/src/routes/index.tsx"], "pull_request");
  assert.equal(plan.web_next, true);
  assert.equal(plan.web_next_e2e, true);
  assert.equal(plan.frontend, false);
  assert.equal(plan.frontend_e2e, false);
  assert.deepEqual(plan.docker_matrix.include.map(({ image }) => image), ["backend"]);
});

test("web-next inputs rebuild the backend image that bundles the web app", () => {
  for (const file of ["frontend/bunfig.toml", "frontend/apps/web-next/src/main.tsx"]) {
    const plan = planCi([file], "pull_request");
    const backend = plan.docker_matrix.include.find(({ image }) => image === "backend");
    assert.equal(backend?.build_contexts, "web=./frontend", file);
  }
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  assert.match(workflow, /build-contexts: \$\{\{ matrix\.build_contexts \}\}/);
});

test("missing, failed, cancelled and unexpectedly skipped required jobs fail the gate", () => {
  const plan = planCi([appFile], "pull_request");
  for (const job of Object.keys(plan.expected_jobs).filter((job) => plan.expected_jobs[job])) {
    for (const result of ["failure", "cancelled", "skipped", "timed_out", undefined]) {
      const needs = resultsFor(plan);
      needs[job] = result ? { result } : undefined;
      assert.ok(evaluateCi(plan.expected_jobs, needs).some((error) => error.startsWith(`${job}:`)), `${job}: ${result}`);
    }
  }
});

test("optional jobs cannot hide a failure and unknown jobs cannot bypass the gate", () => {
  const plan = planCi([docsFile], "pull_request");
  const needs = resultsFor(plan);
  needs.frontend.result = "failure";
  assert.ok(evaluateCi(plan.expected_jobs, needs).length);
  needs.frontend.result = "skipped";
  needs.new_job = { result: "success" };
  assert.ok(evaluateCi(plan.expected_jobs, needs).some((error) => error.startsWith("new_job:")));
  assert.ok(evaluateCi({}, {}).length);
  assert.throws(() => evaluateCi(null, needs));
});

test("both browser suites need a successful audit before they can allocate runners", () => {
  const workflow = (name) => fs.readFileSync(path.join(root, ".github/workflows", name + ".yml"), "utf8");
  const ci = workflow("ci");
  for (const job of ["frontend-e2e", "frontend-web-next-e2e", "frontend-web-next-probes"]) {
    const block = ci.split("\n  " + job + ":\n")[1].split(/\n  [a-z][a-z0-9-]*:\n/)[0];
    assert.match(block, /^    needs: \[changes, dependencies\]$/m);
    assert.match(block, /^    if: needs\.changes\.outputs\.(frontend_e2e|web_next_e2e|web_next_probes) == 'true'$/m);
  }
  for (const caller of [ci, workflow("security")]) {
    assert.match(caller, /^  dependencies:\n    uses: \.\/\.github\/workflows\/dependency-audit\.yml$/m);
    assert.match(caller, /uses: \.\/\.github\/workflows\/source-scan\.yml\n    with:\n      base_sha:/);
  }
});

test("a failed audit stays red even when browser jobs never start", () => {
  for (const event of ["pull_request", "merge_group", "workflow_dispatch", "push"]) {
    const plan = planCi(["frontend/bun.lock"], event);
    const needs = resultsFor(plan);
    needs["frontend-e2e"].result = "skipped";
    needs["frontend-web-next-e2e"].result = "skipped";
    needs.dependencies.result = "failure";
    const errors = evaluateCi(plan.expected_jobs, needs);
    assert.ok(errors.some((error) => error.startsWith("dependencies: failure")), event);
    assert.ok(errors.some((error) => error.startsWith("frontend-web-next-e2e: skipped")), event);
  }
  const plan = planCi([docsFile], "pull_request");
  const needs = resultsFor(plan);
  assert.equal(needs.dependencies.result, "success");
  delete needs.dependencies;
  delete plan.expected_jobs.dependencies;
  assert.ok(evaluateCi(plan.expected_jobs, needs).includes("dependencies must always be required"));
});

test("a broken scope job cannot turn the aggregate green", () => {
  const plan = planCi([docsFile], "pull_request");
  const needs = resultsFor(plan);
  needs.changes.result = "failure";
  assert.ok(evaluateCi(plan.expected_jobs, needs).length);
  const run = spawnSync(process.execPath, [path.join(root, ".github/scripts/ci-gate.mjs")], {
    env: { ...process.env, EXPECTED_JOBS: "", JOB_RESULTS: JSON.stringify(needs) }, timeout: 5_000,
  });
  assert.equal(run.status, 1);
});

test("every worker in ci.yml is included in the scope plan and aggregate needs", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const jobs = [...workflow.slice(workflow.indexOf("\njobs:")).matchAll(/^  ([a-z][a-z0-9-]*):$/gm)].map((match) => match[1]);
  const workers = jobs.filter((job) => job !== "ci").sort();
  assert.deepEqual(Object.keys(planCi([], "push").expected_jobs).sort(), workers);
  const aggregate = workflow.slice(workflow.indexOf("\n  ci:"));
  const needs = aggregate.slice(aggregate.indexOf("    needs:"), aggregate.indexOf("    steps:"));
  assert.deepEqual([...needs.matchAll(/^      - ([a-z0-9-]+)$/gm)].map((match) => match[1]).sort(), workers);
});

test("workflow selection matches the required-job plan for each kind of change", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  for (const event of ["pull_request", "merge_group", "push", "workflow_dispatch"]) {
    for (const files of [[skillsFile], [probeFile], [integrationFile], [appFile], [backendFile], [docsFile], [pythonUnit], [reactUnit], [reactUnit, backendFile], ["frontend/bun.lock"], ["frontend/scripts/frontend-dev.mjs"], ["frontend/packages/whats-new/releases.json"], [appFile, backendFile], []]) {
      const plan = planCi(files, event, { baseRef: "develop" });
      for (const [job, required] of Object.entries(plan.expected_jobs)) {
        if (["changes", "security", "dependencies"].includes(job)) continue;
        const block = workflow.split(`\n  ${job}:\n`)[1]?.split(/\n  [a-z][a-z0-9-]*:\n/)[0];
        const condition = block?.match(/^    if: needs\.changes\.outputs\.([a-z0-9_]+) == 'true'$/m);
        assert.ok(condition, `${job} must use the canonical scope output`);
        assert.equal(plan[condition[1]], required, `${event}, ${files}: ${job}`);
      }
    }
  }
});

test("a pull request is classified by its own diff, the merge queue runs everything, and a bad base runs everything", () => {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "eneo-ci-diff-"));
  const git = (...args) => execFileSync("git", args, {
    cwd, encoding: "utf8", timeout: 5_000,
    env: { ...process.env, GIT_CONFIG_NOSYSTEM: "1", GIT_CONFIG_GLOBAL: "/dev/null" },
  }).trim();
  const write = (file, content) => {
    fs.mkdirSync(path.dirname(path.join(cwd, file)), { recursive: true });
    fs.writeFileSync(path.join(cwd, file), content);
  };
  try {
    git("init", "--quiet");
    git("config", "user.name", "CI contract test");
    git("config", "user.email", "ci@example.invalid");
    const scope = (baseSha, head, event = "pull_request", revision) => {
      const eventPath = path.join(cwd, "event.json");
      fs.writeFileSync(eventPath, JSON.stringify(event === "pull_request"
        ? { pull_request: { base: { sha: baseSha, ref: "develop" }, head: { sha: revision } } }
        : { merge_group: { base_sha: baseSha } }));
      return spawnSync(process.execPath, [path.join(root, ".github/scripts/ci-change-scope.mjs"), "--github-event"], {
        cwd, encoding: "utf8", timeout: 5_000,
        env: { ...process.env, GITHUB_EVENT_NAME: event, GITHUB_EVENT_PATH: eventPath, GITHUB_SHA: head,
          GITHUB_REF: revision ? "refs/pull/42/merge" : "", GITHUB_STEP_SUMMARY: "" },
      });
    };
    write(backendFile, "original\n");
    git("add", "."); git("commit", "--quiet", "-m", "develop");
    write(backendFile, "earlier queued PR\n");
    git("add", "."); git("commit", "--quiet", "-m", "preceding candidate");
    const preceding = git("rev-parse", "HEAD");
    write(appFile, "later queued PR\n");
    git("add", "."); git("commit", "--quiet", "-m", "candidate");
    let head = git("rev-parse", "HEAD");
    assert.deepEqual(changedFiles(preceding, head, cwd), [appFile]);
    let run = scope(preceding, head);
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /^full=false$/m);
    assert.match(run.stdout, /^frontend=true$/m);
    assert.match(run.stdout, /^backend=false$/m);
    // A queue entry's diff leaves out the entries ahead of it, and publication reuses
    // the queue's result for the commit that lands: the queue validates everything.
    run = scope(preceding, head, "merge_group");
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /^full=true$/m);
    assert.match(run.stdout, /^backend=true$/m);
    fs.mkdirSync(path.join(cwd, "docs"));
    git("mv", backendFile, "docs/moved.md");
    git("commit", "--quiet", "-m", "move out of backend");
    const moved = git("rev-parse", "HEAD");
    assert.deepEqual(changedFiles(head, moved, cwd).sort(), [backendFile, "docs/moved.md"].sort());
    assert.throws(() => changedFiles("", moved, cwd));
    // Missing history is a full-run fallback at the CLI boundary.
    run = scope("f".repeat(40), moved);
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /^full=true$/m);
    assert.deepEqual(JSON.parse(run.stdout.match(/^web_next_matrix=(.*)$/m)[1]), planCi([], "merge_group").web_next_matrix);
    assert.match(run.stdout, /^docker=true$/m);

    write("backend/src/eneo/jobs/job_models.py", "changed\n");
    git("add", "backend/src/eneo/jobs/job_models.py");
    git("commit", "--quiet", "-m", "jobs");
    const jobs = git("rev-parse", "HEAD");
    run = scope(moved, jobs);
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /^web_next_e2e=true$/m);
    const matrix = JSON.parse(run.stdout.match(/^web_next_matrix=(.*)$/m)[1]);
    assert.deepEqual(matrix, developPr("backend/src/eneo/jobs/job_models.py").web_next_matrix);
    assert.match(run.stdout, /^web_next_walk_scope=minimal$/m);
    assert.equal(matrix.include.length, 3);
    // Moving production code into the tests cannot qualify as a test-only diff.
    fs.mkdirSync(path.join(cwd, path.dirname(integrationFile)), { recursive: true });
    git("mv", "backend/src/eneo/jobs/job_models.py", integrationFile);
    git("commit", "--quiet", "-m", "move runtime into tests");
    run = scope(jobs, git("rev-parse", "HEAD"));
    assert.equal(run.status, 0, run.stderr);
    assert.match(run.stdout, /^web_next_e2e=true$/m);
    assert.match(run.stdout, /^docker_backend=true$/m);

    // The branch was created before develop changed a shared input. GitHub
    // tests a merge with that newer develop, while the payload can still
    // report the older base. Both commits on the PR belong to its own diff.
    const oldBase = git("rev-parse", "HEAD");
    git("switch", "--quiet", "-c", "pr");
    write(skillsFile, "skill\n");
    git("add", skillsFile); git("commit", "--quiet", "-m", "change Skills");
    const first = git("rev-parse", "HEAD");
    write("backend/src/eneo/collections/service.py", "collection\n");
    git("add", "backend/src/eneo/collections/service.py"); git("commit", "--quiet", "-m", "change knowledge");
    const prHead = git("rev-parse", "HEAD");
    git("switch", "--quiet", "-c", "target", oldBase);
    write("frontend/bun.lock", "upstream only\n");
    git("add", "frontend/bun.lock"); git("commit", "--quiet", "-m", "advance develop");
    const newBase = git("rev-parse", "HEAD");
    git("merge", "--quiet", "--no-ff", "-m", "test merge", prHead);
    const merge = git("rev-parse", "HEAD");
    for (const base of [oldBase, newBase]) {
      run = scope(base, merge, "pull_request", prHead);
      assert.equal(run.status, 0, run.stderr);
      assert.match(run.stdout, /^web_next_walk_scope=knowledge,skills$/m);
      assert.match(run.stdout, /^frontend_shared=false$/m);
    }
    for (const [base, candidate, revision] of [[oldBase, merge, first], [oldBase, prHead, prHead],
      [first, merge, prHead], ["bad", merge, prHead], [oldBase, merge, "bad"]]) {
      run = scope(base, candidate, "pull_request", revision);
      assert.equal(run.status, 0, run.stderr);
      assert.match(run.stdout, /^full=true$/m);
      assert.match(run.stdout, /^web_next_walk_scope=$/m);
    }
  } finally {
    fs.rmSync(cwd, { recursive: true, force: true });
  }
});

test("develop PRs keep the owning checks for integration tests and standalone browser probes", () => {
  const backend = developPr(integrationFile, "backend/tests/integration/shared_application.py");
  assert.ok(backend.backend && backend.schema && backend.route_metadata);
  assert.ok(backend.expected_jobs["backend-quality"] && backend.expected_jobs["backend-tests"]);
  assert.equal(backend.web_next_probes, false);
  const probes = developPr(probeFile, "frontend/apps/web-next/tests/responsive-measure.spec.ts");
  assert.ok(probes.web_next && probes.web_next_probes);
  for (const plan of [backend, probes]) {
    assert.equal(plan.web_next_e2e || plan.frontend_e2e || plan.docker, false);
    assert.deepEqual(plan.web_next_matrix.include, []);
    assert.deepEqual(evaluateCi(plan.expected_jobs, resultsFor(plan)), []);
  }
});

test("both Vitest shards run to completion under the same required job", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const unit = workflow.split("\n  frontend-web-next-tests:\n")[1].split("\n  frontend-e2e:\n")[0];
  assert.match(unit, /fail-fast: false\n      matrix:\n        shard: \[1, 2\]/);
  assert.ok(unit.includes("bun run --filter '@eneo/web-next' test --shard=${{ matrix.shard }}/2"));
  assert.doesNotMatch(unit, /continue-on-error/);
});

test("develop PRs keep the core and add affected flows and screens", () => {
  const flow = (plan) => plan.web_next_matrix.include.find(({ leg }) => leg === "pr-flows");
  for (const [area, file, extra] of [
    ["minimal", "backend/src/eneo/jobs/job_models.py"],
    ["account", "frontend/apps/web-next/src/features/account/account.tsx", "account"],
    ["admin", "backend/src/eneo/users/service.py", "admin-users"],
    ["apps", "backend/src/eneo/apps/service.py", "app-result-actions"],
    ["assistants", "backend/src/eneo/assistants/service.py", "editor-sections"],
    ["chat", "frontend/apps/web-next/src/features/chat/composer.tsx", "chat-parity"],
    ["chat", "frontend/apps/web-next/src/components/ai-elements/message.tsx", "answer-presentation"],
    ["dashboard", "backend/src/eneo/dashboard/api/router.py", "assistant-discovery"],
    ["knowledge", "backend/src/eneo/collections/service.py", "knowledge-parity"],
    ["knowledge", "backend/src/eneo/integration/service.py", "sharepoint-parity"],
    ["knowledge", "backend/src/eneo/websites/website.py", "space-knowledge"],
    ["skills", skillsFile, "skills-parity"],
    ["spaces", "backend/src/eneo/spaces/service.py", "space-members"],
    ["widget", "frontend/apps/web-next/src/features/widget/settings.tsx", "widget-preview"],
    ["whats-new", "backend/src/eneo/whats_new/service.py", "navigation"],
  ]) {
    const plan = developPr(file);
    assert.equal(plan.web_next_walk_scope, area, file);
    assert.ok(plan.web_next_e2e && !plan.web_next_probes, file);
    assert.equal(plan.web_next_matrix.include.length, 3);
    assert.ok(plan.docker_backend, file);
    assert.equal(plan.frontend_e2e, file.startsWith("backend/"));
    if (extra) assert.match(` smoke ${extra}.spec.ts `, new RegExp(flow(plan).grep), file);
    for (const spec of prFlowSpecs(area)) {
      assert.ok(fs.existsSync(path.join(root, "frontend/apps/web-next/tests", spec + ".spec.ts")), spec);
    }
  }
  const combined = developPr(skillsFile, "backend/src/eneo/skills/api/router.py", integrationFile,
    "frontend/packages/whats-new/releases.json", "backend/src/eneo/collections/service.py");
  assert.equal(combined.web_next_walk_scope, "knowledge,skills");
  assert.ok(combined.web_next && combined.backend && combined.frontend && combined.frontend_e2e);
  assert.match(flow(combined).grep, /skills-parity/);
  assert.match(flow(combined).grep, /sharepoint-parity/);
  const messages = "frontend/apps/web-next/src/lib/i18n/messages/en.json";
  assert.equal(developPr(skillsFile, messages).web_next_walk_scope, "skills");
  assert.equal(developPr(messages).web_next_walk_scope, "minimal");
});

test("only the sampled PR walks narrow routes and the upload worker follows pending results", () => {
  const legs = developPr("backend/src/eneo/jobs/job_models.py").web_next_matrix.include;
  assert.deepEqual(legs.map(({ leg }) => leg), ["pr-flows", "pr-phone", "pr-walks"]);
  assert.deepEqual(legs.map(({ walk_scope }) => walk_scope), [undefined, undefined, "minimal"]);
  assert.deepEqual(legs.filter(({ upload_worker }) => upload_worker).map(({ leg }) => leg), ["pr-flows"]);
  const owners = (name, tags = "") => {
    const title = `smoke ${name}.spec.ts test ${tags}`;
    return legs.filter(({ grep, grep_invert }) =>
      new RegExp(grep, "i").test(title) && !new RegExp(grep_invert, "i").test(title)).map(({ leg }) => leg);
  };
  for (const spec of ["smoke", "web-app", "auth-parity", "session-expiry", "csp", "chat", "chat-draft",
    "admin-user-editor", "assistant-document-template-parity", "widget-embed", "app-result", "migration-contracts"]) {
    assert.deepEqual(owners(spec), ["pr-flows"], spec);
  }
  assert.deepEqual(owners("editor-sections", "@pr-core"), ["pr-flows"]);
  assert.deepEqual(owners("editor-sections"), []);
  assert.deepEqual(owners("migration-contracts", "@upload-worker"), []);
  assert.deepEqual(owners("skills-parity"), []);
  assert.deepEqual(owners("a11y-routes", "@axe-phone-light"), ["pr-phone"]);
  assert.deepEqual(owners("a11y-routes", "@axe-phone-dark"), ["pr-walks"]);
  for (const parity of ["@layout-odd", "@layout-even"]) {
    assert.deepEqual(owners("layout-shift", `@layout-shift ${parity} @pr-phone-layout`), ["pr-phone"]);
    assert.deepEqual(owners("layout-shift", `@layout-shift ${parity}`), ["pr-walks"]);
  }
  assert.deepEqual(owners("responsive-contract", "@size-390x844"), ["pr-phone"]);
  assert.deepEqual(owners("responsive-contract", "@size-667x300"), ["pr-walks"]);
  assert.deepEqual(owners("responsive-contract", "@size-320x568"), []);
  for (const file of ["ui-probes", "responsive-measure"]) assert.deepEqual(owners(file), ["pr-phone"]);
});

test("unknown inputs, shared UI, authentication, releases and merge candidates retain the full browser plan", () => {
  const fullBrowser = (plan) => {
    assert.equal(plan.web_next_e2e, true);
    assert.deepEqual(plan.web_next_matrix, planCi([], "merge_group").web_next_matrix);
    assert.equal(plan.web_next_matrix.include.length, 8);
    assert.equal(plan.web_next_walk_scope, "");
    assert.equal(plan.web_next_probes, false);
  };
  for (const file of [skillsFile, integrationFile, probeFile]) {
    for (const extra of [backendFile, "backend/src/eneo/authentication/service.py", "backend/src/eneo/roles/permissions.py",
      "frontend/bun.lock", "frontend/apps/web-next/src/styles/globals.css", "frontend/apps/web-next/src/routeTree.gen.ts",
      "frontend/apps/web-next/src/routes/login.tsx", "frontend/apps/web-next/src/components/astryx/button.tsx",
      "frontend/apps/web-next/src/theme/eneo-theme.ts", "frontend/apps/web-next/playwright.config.ts", "unknown/path",
      "frontend/apps/web-next/tests/skills-parity.spec.ts", "frontend/apps/web-next/tests/helpers.ts", "e2e/seed.py",
      "frontend/apps/web-next/src/lib/breakpoints.ts", "frontend/apps/web-next/src/components/providers.tsx",
      ".github/workflows/ci.yml", ".github/scripts/ci-web-next-matrix.mjs"]) {
      fullBrowser(developPr(file, extra));
    }
    for (const event of ["merge_group", "workflow_dispatch", "push", "workflow_call"]) {
      fullBrowser(planCi([file], event, { baseRef: "develop" }));
    }
    fullBrowser(planCi([file], "pull_request", { baseRef: "release/1.0" }));
    fullBrowser(planCi([file], "pull_request", { baseRef: "develop", publication: true }));
    fullBrowser(planCi([file], "pull_request"));
  }
  fullBrowser(developPr());
  fullBrowser(developPr(probeFile, integrationFile));
  fullBrowser(developPr("frontend/apps/web-next/tests/new-feature.spec.ts"));
  fullBrowser(developPr("frontend/apps/web-next/src/routes/login.tsx", reactUnit));
  fullBrowser(developPr(".github/workflows/ci.yml", "frontend/apps/web-next/tests/editor-sections.spec.ts"));
});

test("the gate requires the selected browser job even after a successful audit", () => {
  for (const [file, job] of [
    [skillsFile, "frontend-web-next-e2e"],
    [backendFile, "frontend-web-next-e2e"],
    [probeFile, "frontend-web-next-probes"],
  ]) {
    const plan = developPr(file);
    for (const result of ["failure", "skipped", "cancelled"]) {
      const needs = resultsFor(plan);
      needs[job].result = result;
      assert.ok(evaluateCi(plan.expected_jobs, needs).some((error) => error.startsWith(job + ":")));
    }
  }
});

test("the full web-next schedule owns every case exactly once, with upload in its own phase", () => {
  const workflow = fs.readFileSync(path.join(root, ".github/workflows/ci.yml"), "utf8");
  const block = (name) => workflow.split(`\n  ${name}:\n`)[1].split(/\n  [a-z][a-z0-9-]*:\n/)[0];
  const scope = "E2E_WALK_SCOPE: ${{ needs.changes.outputs.web_next_walk_scope }}";
  assert.ok(block("frontend-web-next-e2e").includes("E2E_WALK_SCOPE: ${{ matrix.walk_scope }}"));
  assert.ok(!block("frontend-web-next-e2e").includes(scope));
  assert.ok(block("frontend-web-next").includes(scope));
  assert.ok(block("changes").includes("web_next_matrix: ${{ steps.scope.outputs.web_next_matrix }}"));
  const specs = fs.readdirSync(path.join(root, "frontend/apps/web-next/tests")).filter((file) => file.endsWith(".spec.ts"));
  const cells = new Map([
    ["a11y-routes.spec.ts", ["@a11y-routes @phone", "@a11y-routes @ipad", "@a11y-routes @mini @ipad"]],
    ["responsive-contract.spec.ts", ["@contract @phone", "@contract @ipad"]],
    ["keyboard-focus.spec.ts", ["@keyboard @desktop"]],
    ["layout-shift.spec.ts", ["@layout-shift @layout-odd", "@layout-shift @layout-even"]],
    ["responsive-text-size.spec.ts", ["@text-size"]],
    ["turn-and-resize.spec.ts", ["@turn"]],
    ["forced-colors.spec.ts", ["@forced-colors"]],
    ["a11y.spec.ts", ["@a11y-dark", "@a11y-light", ""]],
    ["motion.spec.ts", ["@motion"]],
  ]);
  for (const event of ["merge_group", "workflow_dispatch", "push"]) {
    const legs = planCi([skillsFile], event, { baseRef: "develop" }).web_next_matrix.include;
    const count = 8;
    assert.ok(legs.every((leg) => !leg.walk_scope));
    assert.equal(legs.length, count);
    assert.equal(new Set(legs.map(({ leg }) => leg)).size, count);
    assert.equal(legs.filter((leg) => leg.upload_worker).length, 1);
    const owners = new Set();
    const matches = (title) => legs.filter(({ grep, grep_invert }) =>
      new RegExp(grep, "i").test(title) && !new RegExp(grep_invert, "i").test(title));
    for (const spec of specs) {
      for (const tags of cells.get(spec) ?? [""]) {
        const title = `smoke ${spec} test ${tags}`;
        const selected = matches(title);
        assert.equal(selected.length, 1, title);
        const owner = selected[0];
        owners.add(owner.leg);
        if (cells.has(spec)) assert.notEqual(owner.grep, ".", title);
        if (spec === "app-result.spec.ts") assert.equal(owner.upload_worker, true);
      }
    }
    assert.equal(owners.size, legs.length);
    assert.deepEqual(matches("smoke migration-contracts.spec.ts test @upload-worker"), []);
  }
  const probes = block("frontend-web-next-probes");
  assert.match(probes, /--no-deps tests\/ui-probes\.spec\.ts tests\/responsive-measure\.spec\.ts/);
  assert.doesNotMatch(probes, /docker compose/);
});
