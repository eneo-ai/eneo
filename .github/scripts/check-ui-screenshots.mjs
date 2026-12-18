import fs from "node:fs";
import { pathToFileURL } from "node:url";
import { prSection } from "./pr-section.mjs";

// GitHub inserts either Markdown or a sized HTML image when pasting.
// Check references only. Never fetch a URL supplied in a PR description.
function imageUrl(cell) {
  const markdown = /^!\[[^\]]*\]\((https:\/\/[^\s)]+)\)$/i.exec(cell);
  const html = /^<img\b[^>]*\ssrc=["'](https:\/\/[^"'\s]+)["'][^>]*>$/i.exec(cell);
  const url = markdown?.[1] ?? html?.[1];
  return url && URL.canParse(url) ? new URL(url).href : null;
}

export function screenshotAdvice(body) {
  const screenshots = prSection(body, "Screenshots") ?? "";
  const noUI = /^No UI change\.?$/im;
  if (noUI.test(screenshots) || (!screenshots && noUI.test(prSection(body, "Accessibility")))) {
    return null;
  }
  const skip = /^skip:(.*)$/i.exec(screenshots);
  if (skip) {
    const reason = skip[1].trim();
    if (!/\p{L}/u.test(reason) || /^(?:n\/a|todo|reason|<.*>)$/i.test(reason)) {
      return "Add a short reason after Skip: under Screenshots.";
    }
    return null;
  }

  const devices = new Set();
  const images = new Set();
  for (const line of screenshots.split("\n")) {
    if (!line.includes("|")) continue;
    const cells = line.replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
    const device = /^(desktop|mobile)\b/i.exec(cells[0])?.[1].toLowerCase();
    if (!device) continue;
    const before = imageUrl(cells[1] ?? "");
    const after = imageUrl(cells[2] ?? "");
    if (!before || !after || before === after || images.has(before) || images.has(after)) {
      return "Add separate Before and After images to each Desktop and Mobile row under Screenshots.";
    }
    devices.add(device);
    images.add(before);
    images.add(after);
  }
  if (devices.size === 2) return null;
  return "Under Screenshots, add Desktop and Mobile before/after images or write Skip: with a short reason. " +
    "For non-UI work, No UI change under Accessibility is enough.";
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const advice = screenshotAdvice(fs.readFileSync(process.argv[2], "utf8"));
  if (advice) {
    console.log("::warning title=UI screenshots::" + advice + " See .github/PROJECT_WORKFLOW.md#ui-screenshots.");
  }
}
