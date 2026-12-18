import fs from "node:fs";
import { pathToFileURL } from "node:url";

function section(lines, heading) {
  const content = [];
  let found = false;
  for (const line of lines) {
    const title = /^##[ \t]+(.+)$/.exec(line);
    if (title) {
      if (found) break;
      found = title[1].trim().toLowerCase() === heading;
    } else if (found && line.trim()) {
      content.push(line.trim());
    }
  }
  return content.join("\n");
}

// GitHub inserts either Markdown or a sized HTML image when pasting.
// Check references only. Never fetch a URL supplied in a PR description.
function imageUrl(cell) {
  const markdown = /^!\[[^\]]*\]\((https:\/\/[^\s)]+)\)$/i.exec(cell);
  const html = /^<img\b[^>]*\ssrc=["'](https:\/\/[^"'\s]+)["'][^>]*>$/i.exec(cell);
  const url = markdown?.[1] ?? html?.[1];
  return url && URL.canParse(url) ? new URL(url).href : null;
}

export function screenshotAdvice(body) {
  // Keep inline code intact so a quoted `<!--` cannot swallow later headings.
  const lines = (body ?? "")
    .replace(/`[^`\r\n]*`|<!--[\s\S]*?-->/g, (match) => match.startsWith("`") ? match : "")
    .split(/\r?\n/);
  const screenshots = section(lines, "screenshots");
  const noUI = /^No UI change\.?$/im;
  if (noUI.test(screenshots) || (!screenshots && noUI.test(section(lines, "accessibility")))) {
    return null;
  }
  if (/^skip:/i.test(screenshots)) {
    const reason = screenshots.slice("Skip:".length).trim();
    if (
      screenshots.includes("\n") ||
      !/\p{L}/u.test(reason) ||
      /^(?:n\/a|todo|reason|<.*>)$/i.test(reason)
    ) {
      return "Under Screenshots, put Skip: and a short reason on a single line.";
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
