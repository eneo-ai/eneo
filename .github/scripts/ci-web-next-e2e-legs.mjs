import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { prFlowSpecs, webNextMatrix } from "./ci-web-next-matrix.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
const app = path.join(root, "frontend/apps/web-next");

/** The cases a selection holds, keyed by their title path, with their tags. */
function list(scope, args = [], swapCommand = "") {
  const playwright = path.join(app, "node_modules/.bin/playwright");
  const options = ["test", "--list", "--pass-with-no-tests", "--reporter=json", ...args];
  const run = spawnSync(playwright, options, {
    cwd: app,
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
    // The config refuses to start without a target; listing never reaches it.
    env: {
      ...process.env, E2E_WALK_SCOPE: scope, TWO_RELEASE_SWAP_CMD: swapCommand,
      E2E_BASE_URL: process.env.E2E_BASE_URL ?? "http://localhost:8124",
    },
  });
  if (run.status !== 0) {
    // A spec that throws while loading (a viewport without a device group) is in the report.
    let errors = "";
    try {
      errors = JSON.parse(run.stdout).errors.map((error) => error.message).join("\n");
    } catch {}
    const cause = [run.error?.message, errors, run.stderr].filter(Boolean).join("\n");
    throw new Error(`playwright --list ${args.join(" ")} failed:\n${cause}`);
  }
  const cases = new Map();
  const visit = (suite, titles) => {
    for (const spec of suite.specs ?? []) {
      for (const test of spec.tests) {
        if (test.projectName === "setup") continue;
        const key = [test.projectName, ...titles, spec.title].join(" › ");
        if (cases.has(key)) throw new Error(`Duplicate Playwright case: ${key}`);
        cases.set(key, {
          file: path.basename(spec.file, ".spec.ts"),
          tags: spec.tags.map((tag) => tag.replace(/^@/, "")),
        });
      }
    }
    for (const child of suite.suites ?? []) visit(child, [...titles, child.title]);
  };
  for (const suite of JSON.parse(run.stdout).suites) visit(suite, [suite.title]);
  return cases;
}

// Compare the actual Playwright selections with their intended coverage. The
// full inventory and the broad phone leg must never inherit the sampled scope.
const all = list("");
const upload = list("", ["--grep", "@upload-worker"]);
const problems = [];
// Listing never invokes the swap command. Keep the manual release checks
// discoverable without counting them as coverage of a single build.
const release = list("", ["tests/two-release.spec.ts", "--no-deps"], "list-only");
if (release.size !== 4) problems.push(`Expected four two-release cases, found ${release.size}`);
if ([...all.values()].some(({ file }) => file === "two-release")) {
  problems.push("Two-release checks must not run on the single-build stack");
}
// These cases share a file with many editor variants reserved for the queue.
const editors = [...all.values()].filter(({ file, tags }) => file === "editor-sections" && tags.includes("pr-core"));
if (editors.length < 2) problems.push("Missing core editor creation or draft recovery coverage");
if (upload.size !== 1) problems.push("Expected exactly one native upload case");

function verify(scope, expected) {
  const legs = webNextMatrix(scope).include;
  if (legs.filter(({ upload_worker }) => upload_worker).length !== 1) {
    throw new Error("Expected one web-next upload worker");
  }
  const selections = [
    ...legs.map(({ leg, grep, grep_invert, walk_scope = "" }) => ({
      leg, grep, cases: list(walk_scope, ["--grep", grep, "--grep-invert", grep_invert]),
    })),
    { leg: "upload phase", cases: upload },
  ];
  const walkTags = new Set(legs.flatMap(({ grep }) =>
    [...grep.matchAll(/(?:^|\|)@([a-z0-9-]+)/g)].map((match) => match[1]),
  ));
  const seen = new Map();
  for (const { leg, grep, cases } of selections) {
    console.log(`${leg}: ${cases.size} cases`);
    if (!cases.size) problems.push(leg + " selects no cases");
    if (leg === "pr-phone") {
      const cold = [...cases.values()].filter(({ file }) => file === "layout-shift");
      if (cold.length !== 4) problems.push(`Expected four core cold loads in pr-phone, got ${cold.length}`);
    }
    for (const [key, { tags }] of cases) {
      if (!all.has(key) || !expected.has(key)) problems.push(`${key}: unexpected in ${leg}`);
      if (seen.has(key)) problems.push(`${key}: runs in ${seen.get(key)} and ${leg}`);
      seen.set(key, leg);
      // A new device in a full walk must not silently fall through to rest.
      const walk = tags.find((tag) => walkTags.has(tag));
      if (!scope && walk && grep && !grep.startsWith("@")) problems.push(`${key}: a @${walk} case runs in ${leg}`);
    }
  }
  for (const key of expected.keys()) {
    if (!seen.has(key)) problems.push(`${key}: runs in no leg`);
  }
  console.log(`${scope || "full"}: ${seen.size} of ${all.size} cases`);
}

function prCases(scope) {
  // List the sampled routes independently of --grep. Only layout shift
  // registers individual routes. Other walks check the list inside the test.
  const sample = list(scope);
  const files = [...prFlowSpecs(scope), "ui-probes", "responsive-measure"];
  const required = ["pr-core", "upload-worker", "axe-phone-light", "size-390x844",
    "axe-phone-dark", "size-667x300", "keyboard", "forced-colors", "text-size", "layout-shift"];
  const expected = new Set();
  const missing = new Set([...files, ...required]);
  for (const [key, { file, tags }] of sample) {
    missing.delete(file);
    for (const tag of tags) missing.delete(tag);
    if (files.includes(file) || tags.some((tag) => required.includes(tag))) expected.add(key);
  }
  for (const name of missing) problems.push(`PR selection missing ${name}`);
  return expected;
}

verify("", all);
const scope = process.env.E2E_WALK_SCOPE || "minimal";
verify(scope, prCases(scope));
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
