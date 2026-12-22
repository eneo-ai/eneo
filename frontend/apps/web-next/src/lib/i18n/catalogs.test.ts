import { spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, it } from "vitest";
import { loadMessages, locales } from "./locales";

it.each(locales)("loads shared and React-specific messages in %s", async (locale) => {
  const messages = await loadMessages(locale);
  expect(messages.eneo_error_9001).toBeTruthy();
  expect(messages.sharepoint_demo_source_title).toBeTruthy();
});

function checkCatalogs(sv: string, en: string, key = "hello") {
  const root = mkdtempSync(join(tmpdir(), "web-next-catalogs-"));
  try {
    mkdirSync(join(root, "scripts"));
    const messages = join(root, "src/lib/i18n/messages");
    mkdirSync(messages, { recursive: true });
    const check = join(root, "scripts/check-i18n.mjs");
    copyFileSync(join(import.meta.dirname, "../../../scripts/check-i18n.mjs"), check);
    writeFileSync(join(messages, "sv.json"), sv);
    writeFileSync(join(messages, "en.json"), en);
    writeFileSync(join(root, "src/page.ts"), 't("' + key + '")');
    return spawnSync(process.execPath, [check], { cwd: root, encoding: "utf8" });
  } finally {
    rmSync(root, { force: true, recursive: true });
  }
}

it("checks directly edited catalogs without any sibling app", () => {
  const result = checkCatalogs('{"hello":"Hej"}', '{"hello":"Hello"}');
  expect(result.status, result.stderr).toBe(0);
});

it.each([
  ['{"hello":"Hej", "hell\\u006f":"Hej!"}', "hello", "Duplicate i18n key"],
  ['{"hello":{}}', "hello", "string value"],
  ['{"other":"Hej"}', "hello", "locale parity failed"],
  ['{"hello":"Hej"}', "missing", 'page.ts: "missing" missing in sv, en']
])("rejects invalid messages or lookups (%s, %s)", (sv, key, reason) => {
  const result = checkCatalogs(sv, '{"hello":"Hello"}', key);
  expect(result.status).toBe(1);
  expect(result.stderr).toContain(reason);
});
