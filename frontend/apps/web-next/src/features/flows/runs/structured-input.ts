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

// Compare decimal values as written and as they would be sent. Ignore notation
// (1.20e1 and 12 are equal), but catch rounding and underflow to zero.
function decimal(text: string) {
  const [mantissa = "", exponent = "0"] = text.replace(/^[-+]/, "").split(/[Ee]/);
  const [whole = "", fraction = ""] = mantissa.split(".");
  const digits = (whole + fraction).replace(/^0+/, "");
  if (!digits) return "0";
  let end = digits.length;
  while (digits[end - 1] === "0") end--;
  const significant = digits.slice(0, end);
  const power = Number(exponent) - fraction.length + digits.length - significant.length;
  return significant + "e" + power;
}

/** Compare a validated decimal token with the JSON number the run would send. */
export function preservesDecimal(text: string, value: number) {
  return decimal(text) === decimal(String(value));
}

function safeNumber(text: string) {
  const value = Number(text);
  if (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value)))
    return false;
  return preservesDecimal(text, value);
}

// Start just after the opening quote. Matching all escapes in one regexp
// can exhaust the engine's stack on long JSON strings.
function afterString(raw: string, start: number) {
  let end = start;
  while (end < raw.length && raw[end] !== '"') end += raw[end] === "\\" ? 2 : 1;
  return end + 1;
}

/** Preserve answers that would round during JSON.parse for the form to
 * validate. The original digits aren't available in every browser's reviver.
 * Never rewrite quoted content, including numeric field names. */
export function preserveAnswerDigits(raw: string) {
  const tokens = /"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
  const parts: string[] = [];
  let start = 0;
  for (let match = tokens.exec(raw); match; match = tokens.exec(raw)) {
    const token = match[0];
    if (token === '"') {
      tokens.lastIndex = afterString(raw, tokens.lastIndex);
      continue;
    }
    const value = Number(token);
    if (token === String(value) || preservesDecimal(token, value)) continue;
    parts.push(raw.slice(start, match.index), '"', token, '"');
    start = tokens.lastIndex;
  }
  if (!start) return raw;
  parts.push(raw.slice(start));
  return parts.join("");
}

// JSON.parse has already checked the grammar. Inspect the original tokens
// because parsing drops earlier duplicate keys and rounds numbers. A string
// followed by a colon is a key. Escaped spellings must compare by decoded value.
function inspect(raw: string): Problem | undefined {
  const stack: (Set<string> | null)[] = [];
  const tokens = /"|[{}[\]]|-?\d[\d.eE+-]*/g;
  const colon = /\s*:/y;
  for (let match = tokens.exec(raw); match; match = tokens.exec(raw)) {
    const token = match[0];
    switch (token[0]) {
      case "{":
      case "[":
        if (stack.length === MAX_DEPTH) return "depth";
        stack.push(token === "{" ? new Set() : null);
        break;
      case "}":
      case "]":
        stack.pop();
        break;
      case '"': {
        tokens.lastIndex = afterString(raw, tokens.lastIndex);
        const text: string = JSON.parse(raw.slice(match.index, tokens.lastIndex));
        if (text.includes("\0") || /[\uD800-\uDFFF]/u.test(text)) return "unicode";
        colon.lastIndex = tokens.lastIndex;
        if (colon.test(raw)) {
          const keys = stack.at(-1);
          if (keys?.has(text)) return "duplicate";
          keys?.add(text);
        }
        break;
      }
      default:
        if (!safeNumber(token)) return "number";
    }
  }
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
  const problem = inspect(raw);
  if (problem) return { problem };
  return { value };
}
