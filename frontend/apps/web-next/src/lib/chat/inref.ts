import {
  citationMatches,
  replaceCitations,
  sourceIndex,
  splitPendingInref
} from "@eneo/eneo-js/chat/citation-markers";
/** Render-only marker; plain `[N]` in the model's prose is never a citation. */
export const RESOLVED_INREF = /\uE000(\d{1,3})\uE001/g;

/** Indices of sources cited by complete tags, in first-citation order. */
export function citedSourceIndices(text: string, sourceIds: (string | undefined)[]): number[] {
  const indices: number[] = [];
  const seen = new Set<number>();
  for (const match of citationMatches(text)) {
    const index = sourceIndex(match.id, sourceIds);
    if (index < 0 || seen.has(index)) continue;
    seen.add(index);
    indices.push(index);
  }
  return indices;
}

/**
 * Replaces complete inref tags with private numbered markers (1-based index
 * into `sourceIds`, prefix-matched). Tags with no known source are dropped.
 */
export function resolveInrefs(text: string, sourceIds: (string | undefined)[]): string {
  return replaceCitations(text, (id) => {
    const index = sourceIndex(id, sourceIds);
    return index === -1 ? "" : `\uE000${index + 1}\uE001`;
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
