/*
    Copyright (c) 2026 Sundsvalls Kommun
*/

// A citation in every form a model writes it, as the Markdown lexer reads it.
const INREF = /<inref\s+id="[^"]+"\s*(?:\/>|>(?:\s*<\/inref>)?)/g;

// Citations in a row, with the spaces before each.
const INREFS_AND_SPACES = new RegExp(`(?:[ \\t]*${INREF.source})+`, "g");

// What stands right after a word: a space, the end or a mark that closes.
const FOLLOWS_A_WORD = /^[*_~`"'“”‘’«»]*(?:[\s.,;:!?…)\]}]|$)/;

// A citation that has not got to its ">", at the end of a text.
const UNFINISHED_INREF = /<inref(?:\s+(?:id?|id=|id="([^"<>]*)(?:"\s*\/?)?)?)?$/;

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
  const isPending =
    "<inref".startsWith(tail) || "</inref".startsWith(tail) || UNFINISHED_INREF.test(tail);
  return isPending ? [buffer.slice(0, start), tail] : [buffer, ""];
}

/**
 * An answer that was stopped in the middle of a citation ends before it. No
 * more text comes now, so a lone "<" at the end is what the answer says. So is
 * what stands after a quote that was never closed: an id is one word.
 */
export function withoutCutOffInref(answer: string): string {
  return answer.replace(UNFINISHED_INREF, (tag, id = "") => (/\s/.test(id) ? tag : ""));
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
