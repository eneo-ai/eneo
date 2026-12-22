import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { detectMobile } from "../src/lib/core/detectMobile.ts";

const script = fileURLToPath(new URL("./pr-screenshots.mjs", import.meta.url));
const run = promisify(execFile);

test("refuses a remote capture target", async () => {
  await assert.rejects(
    run(process.execPath, [script, "before", "https://example.test/", "--ready", "main"]),
    /Use a local test server/
  );
});

test("captures both viewports with matching server-side mobile detection and touch", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "eneo-capture-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const server = createServer((request, response) => {
    const mobile = detectMobile(request.headers["user-agent"] ?? "");
    response.setHeader("Content-Type", "text/html");
    response.end(`<!doctype html><meta name="viewport" content="width=device-width">
      <main>${request.url}</main>
      <script>
        if ((innerWidth === 390) === ${mobile} && (navigator.maxTouchPoints > 0) === ${mobile})
          document.querySelector("main").id = "ready";
      </script>`);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  for (const revision of ["before", "after"]) {
    const url = `http://127.0.0.1:${server.address().port}/${revision}`;
    const { stdout } = await run(process.execPath, [script, revision, url, "--ready", "#ready"], {
      env: { ...process.env, TMPDIR: dir }
    });
    const dimensions = {};
    for (const file of stdout.trim().split("\n")) {
      const png = await readFile(file);
      dimensions[basename(file)] = [png.readUInt32BE(16), png.readUInt32BE(20)];
    }
    assert.deepEqual(dimensions, {
      [`desktop-${revision}.png`]: [1280, 800],
      [`mobile-${revision}.png`]: [390, 844]
    });
  }
});
