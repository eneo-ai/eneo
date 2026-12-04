import { replaceCitations, splitPendingInref } from "@eneo/eneo-js/chat/citation-markers";
/** Render-only marker; plain `[N]` in the model's prose is never a citation. */
export const RESOLVED_INREF = /\uE000(\d{1,3})\uE001/g;

/** Pass the resolved capture to Remark so the chip can open its exact passage. */
export function resolveInrefs(
  text: string,
  citationIndex: (id: string) => number | undefined
): string {
  return replaceCitations(text, (id) => {
    const index = citationIndex(id);
    return index === undefined ? "" : `\uE000${index + 1}\uE001`;
  });
}

/** Removes inref tags without replacement (clipboard copy). */
export function stripInrefs(text: string): string {
  return replaceCitations(text, () => "", false, true);
}

/**
 * Hides a partially-streamed `<inref …` fragment at the end of the text so a
 * half-received tag never flashes as raw markup mid-stream.
 */
export function trimPartialInref(text: string): string {
  return splitPendingInref(text)[0];
}
