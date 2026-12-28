/*
    Copyright (c) 2026 Sundsvalls Kommun
*/

const TAG = "<inref";
const CLOSING_TAG = "</inref>";

// A citation in every form a model writes it, as the Markdown lexer reads it.
const INREF = /<inref\s+id="[^"]+"\s*(?:\/>|>(?:\s*<\/inref>)?)/g;

// Citations in a row, with the spaces before each.
const INREFS_AND_SPACES = new RegExp(`(?:[ \\t]*${INREF.source})+`, "g");

// What stands right after a word: a space, the end or a mark that closes.
const FOLLOWS_A_WORD = /^[*_~`"'“”‘’«»]*(?:[\s.,;:!?…)\]}]|$)/;

// The start of a citation, at the end of an answer that was stopped there.
const CUT_OFF_INREF = /<inref(?:\s[^<>]*)?$/;

/**
 * Splits streamed answer text into what can be shown now and a trailing
 * fragment that may still become an `<inref …/>` or `</inref>` tag.
 *
 * Only the text from the last "<" onwards can be an unfinished tag, so
 * everything before it is safe to render, including earlier complete
 * citations. The previous check looked at the first "<" only, so a chunk
 * holding a complete citation followed by the start of another released the
 * unfinished tag as visible text.
 */
export function splitPendingInref(buffer: string): [ready: string, pending: string] {
  const start = buffer.lastIndexOf("<");
  if (start === -1) return [buffer, ""];
  const tail = buffer.slice(start);
  if (!couldBecomeTag(tail) || tail.includes(">")) return [buffer, ""];
  return [buffer.slice(0, start), tail];
}

/**
 * An answer that was stopped in the middle of a citation ends before it. No
 * more text comes now, so a lone "<" at the end is what the answer says.
 */
export function withoutCutOffInref(answer: string): string {
  return answer.replace(CUT_OFF_INREF, "");
}

/**
 * An answer without its citations, for a copy or a screen reader: "9–17
 * <inref/>." reads "9–17.". A line break before one stays, and so does the
 * space in "9–17 <inref/>today".
 */
export function stripInrefs(answer: string): string {
  return withoutCutOffInref(answer).replace(
    INREFS_AND_SPACES,
    (inrefs, start: number, text: string) =>
      FOLLOWS_A_WORD.test(text.slice(start + inrefs.length)) ? "" : inrefs.replace(INREF, "")
  );
}

/**
 * True while the fragment is a prefix of a citation tag. The renderer only
 * accepts `<inref` followed by whitespace, so `<inreference prose` or
 * `<inref/x` can never become a citation and is released at once instead of
 * being withheld until the next `>`.
 */
function couldBecomeTag(tail: string): boolean {
  if (CLOSING_TAG.startsWith(tail)) return true;
  if (tail.length <= TAG.length) return TAG.startsWith(tail);
  if (!tail.startsWith(TAG)) return false;
  return /^\s/.test(tail.charAt(TAG.length));
}
