import { marked } from "marked";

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
      const [raw, id] = match;
      if (id) yield { id, raw, start: match.index, end: match.index + raw.length };
    }
    return;
  }
  if (!text.includes("<inref")) return;
  const matches = [...text.matchAll(new RegExp(stripOpenTags ? removable : grammar, "g"))];
  const literal = literalCodeMatches(text, matches);
  for (const [i, match] of matches.entries()) {
    const [raw, , id] = match;
    if (!id || literal.has(i)) continue;
    let start = match.index;
    while (start && text[start - 1] === "\\") start--;
    if ((match.index - start) % 2 === 0)
      yield { id: id.toLowerCase(), raw, start: match.index, end: match.index + raw.length };
  }
}

/** Markdown tokens do not expose source offsets. Label each occurrence inside
 * its existing HTML attribute in a scratch copy, so identical examples and
 * actual citations remain distinguishable after Markdown strips container prefixes.
 * @param {string} text @param {RegExpExecArray[]} matches
 */
function literalCodeMatches(text, matches) {
  /** @type {Set<number>} */
  const literal = new Set();
  if (!matches.length || !/[`~\t]| {4}/.test(text)) return literal;
  const prefix = "\uE004";
  // A pre-existing private character must never identify a marked occurrence.
  const plain = text.replaceAll(prefix, "\uFFFD");
  let end = 0;
  let probe = "";
  for (const [i, match] of matches.entries()) {
    const raw = plain.slice(match.index, match.index + match[0].length);
    probe += plain.slice(end, match.index) + raw.replace('id="', `id="${prefix}${i}:`);
    end = match.index + match[0].length;
  }
  const ids = new RegExp(prefix + "(\\d+):", "g");
  marked.walkTokens(marked.lexer(probe + plain.slice(end)), (token) => {
    if (token.type === "code" || token.type === "codespan")
      for (const hit of token.text.matchAll(ids)) literal.add(Number(hit[1]));
  });
  return literal;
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
