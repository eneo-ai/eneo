// The server owns model citation syntax. This reader handles canonical legacy wire
// markers for older callers, and private full-ID tokens in the Markdown view.
export const CITATION_START = "\uE002";
const UUID = "[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}";
const marker = CITATION_START + "(" + UUID + ")\\uE003";
const legacyEnd = "(?:\\/>|>\\s*<\\/inref>)";
// A compatibility reader accepts only the provider spellings the backend recognizes.
// The more permissive removal rule is for plain text and cannot create a chip.
const grammar = "(?:" + marker + '|<inref id="([0-9A-Fa-f]{8})" ?' + legacyEnd + ")";
const removable = "(?:" + marker + '|<inref\\s+id="([^"<>]+)"\\s*(?:' + legacyEnd + "|>))";
const inline = new RegExp("^" + grammar);
const block = new RegExp("^\\s+" + grammar);

/** @param {string} sourceId */
export function citationMarker(sourceId) {
  return CITATION_START + sourceId + "\uE003";
}

/** Reserve the two private Markdown token openers even across chunk boundaries.
 * @param {string} text */
export function displayProse(text) {
  return text.replaceAll(CITATION_START, "&#xE002;").replaceAll("\uE000", "&#xE000;");
}

/** Called inside a Markdown tokenizer, which already handles escapes and code.
 * @param {string} text @param {boolean} [asBlock] */
export function matchCitation(text, asBlock = false) {
  const match = (asBlock ? block : inline).exec(text);
  return match && { raw: match[0], id: (match[1] ?? match[2]).toLowerCase() };
}

/** For clipboard, source numbering and Markdown engines without tokenizer extensions.
 * Leave escaped tags, literal spans and code blocks intact.
 * @param {string} text @param {boolean} [stripOpenTags] */
export function* citationMatches(text, stripOpenTags = false) {
  // Full IDs come from structural occurrences. Markdown indentation and literal
  // provider examples in the surrounding text cannot change those positions.
  if (text.includes(CITATION_START)) {
    for (const match of text.matchAll(new RegExp(marker, "g"))) {
      yield { id: match[1], raw: match[0], start: match.index, end: match.index + match[0].length };
    }
    return;
  }
  if (!text.includes("<inref")) return;
  const tokens = new RegExp(
    "^( {0,3})(\x60{3,}|~{3,})[^\\n]*|^(?: {4}|\\t)[^\\n]*|\\\\[^\\n]|\x60+|" +
      (stripOpenTags ? removable : grammar),
    "gm"
  );
  let fence = "";
  let span = 0;
  let previous = 0;
  for (const match of text.matchAll(tokens)) {
    const raw = match[0];
    const start = match.index;
    if (span && /\n[ \t]*\n/.test(text.slice(previous, start))) span = 0;
    previous = start + raw.length;
    if (match[2]) {
      const delim = match[2];
      if (!fence) {
        fence = delim;
        span = 0;
      } else if (
        delim[0] === fence[0] &&
        delim.length >= fence.length &&
        !raw.trimStart().slice(delim.length).trim()
      )
        fence = "";
    } else if (!fence) {
      if (raw.startsWith("\x60")) {
        if (!span) span = raw.length;
        else if (span === raw.length) span = 0;
      } else if (!span && (match[3] || match[4]))
        yield { id: (match[3] ?? match[4]).toLowerCase(), raw, start, end: previous };
    }
  }
}

/** @param {string} text @param {(id:string) => string} render @param {boolean} [trimSpace] @param {boolean} [stripOpenTags] */
export function replaceCitations(text, render, trimSpace = false, stripOpenTags = false) {
  let end = 0;
  let result = "";
  for (const match of citationMatches(text, stripOpenTags)) {
    const before = text.slice(end, match.start);
    result += (trimSpace ? before.trimEnd() : before) + render(match.id);
    end = match.end;
  }
  return end ? result + text.slice(end) : text;
}

/** Full IDs match exactly. A historical alias must have one distinct owner.
 * @param {string} id @param {ReadonlyArray<string | undefined>} ids */
export function sourceIndex(id, ids) {
  const key = id.toLowerCase();
  let hit = -1;
  for (const [index, value] of ids.entries()) {
    if (!value) continue;
    const candidate = value.toLowerCase();
    if (candidate !== key && !(key.length === 8 && candidate.startsWith(key))) continue;
    if (hit !== -1 && ids[hit] !== value) return -1;
    if (hit === -1) hit = index;
  }
  return hit;
}

/** @param {string} buffer @returns {[ready:string,pending:string]} */
export function splitPendingInref(buffer) {
  const start = buffer.lastIndexOf("<");
  if (start === -1) return [buffer, ""];
  const tail = buffer.slice(start);
  return "<inref".startsWith(tail) ||
    /^<inref\s[^>]*$/.test(tail) ||
    /^<inref\s[^>]*[^/]>$/.test(tail)
    ? [buffer.slice(0, start), tail]
    : [buffer, ""];
}
