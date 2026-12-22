import { inspectJsonTokens } from "./json-tokens";

export { preserveAnswerDigits, preservesDecimal } from "./json-tokens";

export type JsonInputKey = "json" | "structured";
export type JsonValueInput = Record<string, unknown> | unknown[];

type Problem =
  "required" | "syntax" | "shape" | "number" | "source" | "depth" | "unicode" | "duplicate";
type Result = { value: JsonValueInput; problem?: never } | { problem: Problem; value?: never };

// Bound local parsing and file reads separately from the compact run payload.
// Whitespace in a formatted export never counts toward the server's budget.
export const MAX_JSON_SOURCE_BYTES = 16 * 1024 * 1024;

// Count the outer object or list as level one. Bound nesting before serializing.
const MAX_DEPTH = 64;
const encoder = new TextEncoder();

function tooLarge(text: string, maxBytes: number) {
  return text.length > maxBytes || encoder.encode(text).length > maxBytes;
}

/** Lower bound only. A decimal can be shorter on the server (0.000001 becomes
 * 1e-06). Count it as one byte and leave exact sizing and audio metadata to admission. */
export function exceedsInlineLimit(payload: Record<string, unknown>, maxBytes: number) {
  const minimum = JSON.stringify(payload, (_, value: unknown) =>
    typeof value === "number" && !Number.isSafeInteger(value) ? 0 : value
  );
  return tooLarge(minimum, maxBytes);
}

export function parseStructuredInput(raw: string): Result {
  if (tooLarge(raw, MAX_JSON_SOURCE_BYTES)) return { problem: "source" };
  if (!raw.trim()) return { problem: "required" };
  let value: JsonValueInput | string | boolean | number | null;
  try {
    value = JSON.parse(raw);
  } catch {
    return { problem: "syntax" };
  }
  if (value === null || typeof value !== "object") return { problem: "shape" };
  const problem = inspectJsonTokens(raw, { maxDepth: MAX_DEPTH });
  if (problem) return { problem: problem === "precision" ? "number" : problem };
  return { value };
}
