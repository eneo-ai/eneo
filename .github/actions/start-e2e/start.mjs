import { spawn } from "node:child_process";
import { openSync } from "node:fs";
import path from "node:path";

const { INPUT_APP: app, RUNNER_TEMP: temp, BUILDX_BUILDER: builder } = process.env;
const files = ["-f", "docker-compose.e2e.ci.yml"];
if (app === "web-next") files.push("-f", "docker-compose.e2e.web-app.yml");
else if (app !== "svelte") throw new Error("Unknown E2E app");

if (builder) {
  // Bake resolves the GHA credentials from the action's environment.
  process.env.COMPOSE_BAKE = "true";
  files.push("-f", ".github/actions/start-e2e/cache.yml");
}

// Keep the frontend install and browser setup concurrent with the build.
// The wait step reads the exit code before starting Playwright.
const log = openSync(path.join(temp, "e2e-stack.log"), "w");
const child = spawn("bash", ["-c", `
  while :; do df --output=avail -BM / | tail -n1; sleep 5; done > "$RUNNER_TEMP/disk-free.txt" &
  sampler=$!
  trap 'status=$?; kill "$sampler" 2>/dev/null; echo "$status" > "$RUNNER_TEMP/e2e-stack.exit"' EXIT
  docker compose "$@" up -d --build --wait || exit $?
  echo "Stack healthy after $SECONDS seconds"
`, "start-e2e", ...files], {
  detached: true,
  stdio: ["ignore", log, log],
});
child.unref();
