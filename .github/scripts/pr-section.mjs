/** Visible lines under a level-two PR heading. Missing and empty are distinct. */
export function prSection(body, heading) {
  const lines = (body ?? "").replace(/<!--[\s\S]*?-->/g, "").split(/\r?\n/);
  const section = [];
  let found = false;
  for (const line of lines) {
    const title = /^##[ \t]+(.+)$/.exec(line);
    if (title) {
      if (found) break;
      found = title[1].trim().toLowerCase() === heading.toLowerCase();
    } else if (found && line.trim()) {
      section.push(line.trim());
    }
  }
  return found ? section.join("\n") : null;
}
