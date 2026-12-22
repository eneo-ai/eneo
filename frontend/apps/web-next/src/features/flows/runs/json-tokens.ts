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

export function safeJsonNumber(text: string, value = Number(text)) {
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

// JSON.parse has already checked the grammar. Inspect the original tokens
// because parsing drops earlier duplicate keys and rounds numbers. A string
// followed by a colon is a key. Escaped spellings must compare by decoded value.
type TokenProblem = "duplicate" | "precision";
type InputProblem = TokenProblem | "depth" | "unicode";
export function inspectJsonTokens(raw: string): TokenProblem | undefined;
export function inspectJsonTokens(
  raw: string,
  runInput: { maxDepth: number }
): InputProblem | undefined;
export function inspectJsonTokens(
  raw: string,
  runInput?: { maxDepth: number }
): InputProblem | undefined {
  const stack: (Set<string> | null)[] = [];
  const tokens = /"|[{}[\]]|-?\d[\d.eE+-]*/g;
  const colon = /\s*:/y;
  for (let match = tokens.exec(raw); match; match = tokens.exec(raw)) {
    const token = match[0];
    switch (token[0]) {
      case "{":
      case "[":
        if (stack.length === runInput?.maxDepth) return "depth";
        stack.push(token === "{" ? new Set() : null);
        break;
      case "}":
      case "]":
        stack.pop();
        break;
      case '"': {
        tokens.lastIndex = afterString(raw, tokens.lastIndex);
        colon.lastIndex = tokens.lastIndex;
        const key = colon.test(raw);
        if (!key && !runInput) break;
        const text: string = JSON.parse(raw.slice(match.index, tokens.lastIndex));
        if (runInput && (text.includes("\0") || /[\uD800-\uDFFF]/u.test(text))) return "unicode";
        if (key) {
          const keys = stack.at(-1);
          if (keys?.has(text)) return "duplicate";
          keys?.add(text);
        }
        break;
      }
      default:
        if (!safeJsonNumber(token)) return "precision";
    }
  }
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
