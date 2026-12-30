// Only an eight-hex source id can still become a reference. Before the closing
// quote an id may be shorter, after it all eight digits must be present.
const UNFINISHED_INREF =
  /<inref(?:\s+(?:id?|id=|id="(?:[0-9a-fA-F]{0,8}|[0-9a-fA-F]{8}"\s*\/?))?)?$/;

/**
 * Where to stop showing a streaming answer. Only its last "<" can start a
 * tag that the next chunk completes.
 * @param {string} text
 */
export function settledInrefLength(text) {
  const start = text.lastIndexOf("<");
  if (start === -1) return text.length;
  const tail = text.slice(start);
  return "<inref".startsWith(tail) || "</inref".startsWith(tail) || UNFINISHED_INREF.test(tail)
    ? start
    : text.length;
}

/**
 * Leave out a citation the answer was cut off in. At the end of a finished
 * answer a lone "<" is text, as is an id that could never be completed.
 * @param {string} text
 */
export function withoutCutOffInref(text) {
  return text.replace(UNFINISHED_INREF, "");
}

// A complete tag can also have an unknown id. Its code stays out of copies
// and speech even when no source can be shown for it.
export const COMPLETE_INREF = /<inref\s+id="([^"<>\r\n]*)"\s*(?:\/>|>(?:\s*<\/inref>)?)/g;
const INREFS_AND_SPACES = new RegExp(`(?:[ \\t]*${COMPLETE_INREF.source})+`, "g");
const FOLLOWS_A_WORD = /^[*_~`"'“”‘’«»]*(?:[\s.,;:!?…)\]}]|$)/;

/**
 * Leave out citations and the spaces before them, unless a word needs that
 * space. "9–17 <inref/>." becomes "9–17.", "9–17 <inref/>today" keeps a space.
 * @param {string} text
 */
export function stripInrefs(text) {
  return withoutCutOffInref(text).replace(INREFS_AND_SPACES, (tags, _id, start, answer) =>
    FOLLOWS_A_WORD.test(answer.slice(start + tags.length)) ? "" : tags.replace(COMPLETE_INREF, "")
  );
}
