import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline/promises";
import { parseArgs } from "node:util";
import { chromium } from "playwright";

const {
  positionals: [revision, address, ...extra],
  values: { ready }
} = parseArgs({ allowPositionals: true, options: { ready: { type: "string" } } });

if (!["before", "after"].includes(revision) || !address || extra.length) {
  throw new Error("Usage: bun run screenshots:pr <before|after> <local-url> [--ready <selector>]");
}
if (!ready && !process.stdin.isTTY) {
  throw new Error("Use an interactive terminal or supply --ready with a visible selector.");
}

function isLocal(url) {
  return (
    ["http:", "https:"].includes(url.protocol) &&
    ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname) &&
    !url.username &&
    !url.password
  );
}

const target = new URL(address);
if (!isLocal(target)) throw new Error("Use a local test server with synthetic data.");

const devices = [
  { name: "desktop", viewport: { width: 1280, height: 800 }, mobile: false },
  { name: "mobile", viewport: { width: 390, height: 844 }, mobile: true }
];

const directory = await mkdtemp(join(tmpdir(), "eneo-pr-"));
const browser = await chromium.launch({ headless: Boolean(ready) });
try {
  for (const { name, viewport, mobile } of devices) {
    const context = await browser.newContext({
      viewport,
      isMobile: mobile,
      hasTouch: mobile,
      locale: "sv-SE",
      colorScheme: "light",
      reducedMotion: "reduce",
      serviceWorkers: "block"
    });
    // This filter can miss redirects and WebSockets. Use an isolated test environment.
    await context.route("**/*", (route) =>
      isLocal(new URL(route.request().url())) ? route.continue() : route.abort()
    );
    const page = await context.newPage();
    const response = await page.goto(target.href);
    if (!response?.ok()) throw new Error(`Failed to open the view (HTTP ${response?.status()}).`);
    if (ready) {
      await page.locator(ready).waitFor({ state: "visible" });
    } else {
      const terminal = createInterface({ input: process.stdin, output: process.stdout });
      try {
        await terminal.question(
          `${name} ${revision}: show the synthetic scenario, then press Enter. `
        );
      } finally {
        terminal.close();
      }
    }

    await page.evaluate(() => document.fonts.ready);
    if (new URL(page.url()).origin !== target.origin) {
      throw new Error("The view left the original local server. Capture cancelled.");
    }
    const path = join(directory, `${name}-${revision}.png`);
    await page.screenshot({ path, animations: "disabled", scale: "css" });
    console.log(path);
    await context.close();
  }
} finally {
  await browser.close();
}
