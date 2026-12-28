/**
 * Backend RAG answers cite sources inline with `<inref id="xxxxxxxx"/>` tags,
 * where the id is an 8-hex prefix of the referenced source's id (backend
 * assistants/reference_tags.py). These helpers rewrite the tags
 * to private markers the citation rehype plugin renders as numbered chips,
 * hide a tag that is still streaming in, and strip tags for clipboard copy.
 */

/**
 * A citation in every form a model writes it. The backend saves the sources of
 * the same forms, so one that is not read here would show its source only when
 * the conversation is opened again.
 */
export const INREF_TAG = /<inref\s+id="([0-9a-fA-F]{8})"\s*(?:\/>|>(?:\s*<\/inref>)?)/g;

/** Render-only marker; plain `[N]` in the model's prose is never a citation. */
export const RESOLVED_INREF = /\uE000(\d{1,3})\uE001/g;

function sourceIndex(id: string, sourceIds: (string | undefined)[]): number {
  const prefix = id.toLowerCase();
  return sourceIds.findIndex((sourceId) => sourceId?.startsWith(prefix));
}

/** Indices of sources cited by complete tags, in first-citation order. */
export function citedSourceIndices(text: string, sourceIds: (string | undefined)[]): number[] {
  const indices: number[] = [];
  const seen = new Set<number>();
  for (const match of text.matchAll(INREF_TAG)) {
    const index = sourceIndex(match[1]!, sourceIds);
    if (index < 0 || seen.has(index)) continue;
    seen.add(index);
    indices.push(index);
  }
  return indices;
}

/** A citation that has not got to its ">", at the end of a text. */
const UNFINISHED_INREF = /<inref(?:\s+(?:id?|id=|id="([^"<>]*)(?:"\s*\/?)?)?)?$/;

/** The "<" of a citation that never gets to its ">". */
const BROKEN_INREF = /<(?=inref\b[^<>]*(?:<|$))/g;

/**
 * An answer that was stopped in the middle of a citation ends before it. What
 * stands after a quote that was never closed is text: an id is one word.
 */
function withoutCutOffInref(text: string): string {
  return text.replace(UNFINISHED_INREF, (tag, id = "") => (/\s/.test(id) ? tag : ""));
}

/**
 * An answer for the markdown renderer, with something else in place of each
 * citation. A broken one is shown as it is written. Taken for a tag, it would
 * be hidden with all the text after it. What breaks it off can be the next
 * citation, so the whole ones are replaced last.
 */
export function replaceInrefs(text: string, replacement: (id: string) => string): string {
  if (!text.includes("<inref")) return text;
  return withoutCutOffInref(text)
    .replace(BROKEN_INREF, "&lt;")
    .replace(INREF_TAG, (_tag, id: string) => replacement(id));
}

/**
 * Replaces complete inref tags with private numbered markers (1-based index
 * into `sourceIds`, prefix-matched). Tags with no known source are dropped.
 */
export function resolveInrefs(text: string, sourceIds: (string | undefined)[]): string {
  return replaceInrefs(text, (id) => {
    const index = sourceIndex(id, sourceIds);
    return index === -1 ? "" : `\uE000${index + 1}\uE001`;
  });
}

/** Citations in a row, with the spaces before each. */
const INREFS_AND_SPACES = new RegExp(`(?:[ \\t]*${INREF_TAG.source})+`, "g");

/** What stands right after a word: a space, the end or a mark that closes. */
const FOLLOWS_A_WORD = /^[*_~`"'“”‘’«»]*(?:[\s.,;:!?…)\]}]|$)/;

/**
 * A finished answer without its citations, for a copy or a screen reader:
 * "9–17 <inref/>." reads "9–17.". A line break before one stays, and so does the
 * space in "9–17 <inref/>today". No more text comes, so a lone "<" at the end is
 * what the answer says.
 */
export function stripInrefs(text: string): string {
  return withoutCutOffInref(text).replace(
    INREFS_AND_SPACES,
    (inrefs, _id: string, start: number, answer: string) =>
      FOLLOWS_A_WORD.test(answer.slice(start + inrefs.length)) ? "" : inrefs.replace(INREF_TAG, "")
  );
}

/**
 * Hides a partially-streamed `<inref …` fragment at the end of the text so a
 * half-received tag never flashes as raw markup mid-stream.
 */
export function trimPartialInref(text: string): string {
  const start = text.lastIndexOf("<");
  if (start === -1) return text;
  const fragment = text.slice(start);
  const isPartial =
    "<inref".startsWith(fragment) ||
    "</inref".startsWith(fragment) ||
    UNFINISHED_INREF.test(fragment);
  return isPartial ? text.slice(0, start) : text;
}
