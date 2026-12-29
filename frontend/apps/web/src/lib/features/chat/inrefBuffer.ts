/*
    Copyright (c) 2026 Sundsvalls Kommun
*/

import { settledInrefLength } from "@eneo/eneo-js/assistants/inline-references";

export { stripInrefs, withoutCutOffInref } from "@eneo/eneo-js/assistants/inline-references";

/** Append only complete text to the answer and prepend the rest to the next chunk. */
export function splitPendingInref(buffer: string): [ready: string, pending: string] {
  const end = settledInrefLength(buffer);
  return [buffer.slice(0, end), buffer.slice(end)];
}
