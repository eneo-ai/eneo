import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import { screenshotAdvice } from "./check-ui-screenshots.mjs";
import { userFacingSection } from "./check-user-facing.mjs";

const template = fs.readFileSync(new URL("../pull_request_template.md", import.meta.url), "utf8");
const desktop = "| Desktop | ![Before](https://example.test/1) | ![After](https://example.test/2) |";
const mobile = '| Mobile | <img width="390" src="https://example.test/3" /> | <img src="https://example.test/4" alt="After"> |';
const comparison = "## Screenshots\nMobile and desktop menus open\n" + desktop + "\n" + mobile;

test("the template gives no exemption until the author answers", () => {
  assert.ok(screenshotAdvice(template));
  assert.ok(screenshotAdvice("## User-facing\nNo"));
  assert.ok(screenshotAdvice("## Screenshots\n<!-- Skip: typo -->"));
  assert.ok(screenshotAdvice("<!--\n## Accessibility\nNo UI change\n-->"));
  assert.ok(screenshotAdvice("## Testing\nNo UI change"));
});

test("one existing accessibility answer suffices, even with the commented table", () => {
  assert.equal(screenshotAdvice(template.replace("## Accessibility", "## Accessibility\nNo UI change")), null);
  assert.equal(screenshotAdvice("## Accessibility\r\nNo UI change.\r\n"), null);
  assert.equal(screenshotAdvice("## Accessibility\nTested announcements\n## Screenshots\nNo UI change"), null);
});

test("small changes have a one-line exception, an empty reason still gets advice", () => {
  assert.equal(screenshotAdvice("## Screenshots\nSkip: Corrected spelling."), null);
  assert.equal(screenshotAdvice("## Screenshots\nSkip: Ändrat ett stavfel."), null);
  for (const reason of ["", " ...", " <reason>", " TODO", "\nFixed a typo.", "\n## Testing\nPassed"]) {
    assert.match(screenshotAdvice("## Screenshots\nSkip:" + reason), /single line/);
  }
});

test("GitHub Markdown and HTML images work with both viewport rows", () => {
  assert.equal(screenshotAdvice(comparison), null);
  const rows = template.match(/^\| (?:Desktop|Mobile).*$/gm);
  const filled = rows.map((row, i) =>
    row.replace("| | |", "| ![](https://example.test/b" + i + ") | ![](https://example.test/a" + i + ") |")
  );
  assert.equal(screenshotAdvice("## Screenshots\n" + filled.join("\n")), null);
});

test("missing, duplicate, hidden and placeholder references still get advice", () => {
  for (const body of [
    comparison.replace(mobile, ""),
    comparison.replace("| Mobile |", "| Desktop |"),
    comparison.replace(mobile, "## Testing\n" + mobile),
    comparison.replace("https://example.test/2", "URL"),
    comparison.replace("https://example.test/3", "https://example.test/1"),
    comparison.replace("https://example.test/4", "https://example.test/3"),
    comparison.replace(mobile, "<!-- " + mobile + " -->"),
  ]) assert.ok(screenshotAdvice(body), body);
});

test("code examples cannot supply screenshots or exceptions", () => {
  const rows = [desktop, mobile].join("\n");
  for (const example of [
    "```md\n" + rows + "\n```",
    "  ~~~markdown\n" + rows + "\n  ~~~",
    "````\n```\n" + rows + "\n````",
    "    " + desktop + "\n    " + mobile,
    "\t" + desktop + "\n\t" + mobile,
    "```\nSkip: Example only\n```",
    "    No UI change",
  ]) assert.ok(screenshotAdvice("## Screenshots\n\n" + example), example);
  assert.ok(screenshotAdvice("## Accessibility\n~~~\nNo UI change\n~~~"));
});

test("examples in other sections cannot hide a real comparison", () => {
  const example = "## Testing\n```md\n## Screenshots\n<!--\n```\n";
  assert.equal(screenshotAdvice(example + comparison + "\n<!-- end -->"), null);
  assert.equal(screenshotAdvice("<!--\n```md\n-->\n" + comparison), null);
});

test("screenshot notes stay out of release notes", () => {
  const body = "## User-facing\r\n<!-- hint -->\r\nMenu now opens.\r\n" + comparison;
  assert.equal(userFacingSection(body), "Menu now opens.");
  assert.equal(screenshotAdvice(body), null);
});

test("an inline comment marker cannot hide release notes or the non-UI answer", () => {
  const body = [
    "## Changes",
    "Document the `<!--` marker.",
    "## User-facing",
    "No",
    "## Accessibility",
    "No UI change",
    "## Screenshots",
    "<!-- comparison table -->",
  ].join("\n");
  assert.equal(userFacingSection(body), "No");
  assert.equal(screenshotAdvice(body), null);
});
