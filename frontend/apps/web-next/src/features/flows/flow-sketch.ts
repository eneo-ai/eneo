import type { FlowDiagram } from "./flow-diagram";

type Translate = (key: string, values?: Record<string, string | number>) => string;

const MAX_STEPS = 20;
const MAX_NAME = 64;
const MAX_EXPLANATION = 120;
const MAX_EDGES = 50;
// A fence inside a tilde block, HTML block or comment may be literal text.
const AMBIGUOUS_PREFIX = /~~~|<(?:[a-z][\w-]*(?:\s|\/?>)|[!?])/i;
const ROW = /^([1-9]\d?)\. ([^|]+) <- ((?:0|[1-9]\d?)(?:, ?(?:0|[1-9]\d?))*)(?: \| (.+))?$/u;
const NAME = /^[\p{L}\p{N}][\p{L}\p{M}\p{N} ,()'’-]*$/u;
// Dots normally end a word. Recognize common abbreviations in the two UI languages.
const EXPLANATION =
  /^(?=[\p{L}\p{N}])(?:[\p{L}\p{M}\p{N} ,'’-]|(?:[.?]|\b(?:t\.ex|bl\.a|m\.m|e\.g|i\.e)\.)(?= |$))+$/iu;
// Tool purposes are plain text. Keep the more restrictive sentence grammar for legacy blocks.
const PURPOSE = /^[\p{L}\p{N}][\p{L}\p{M}\p{N}\p{P} +]*$/u;
const POSSIBLE_REFERENCE = /[\/\\@*_#\x60]|\.(?=[\p{L}\p{N}])|:(?=\p{L})/u;
const ABBREVIATION = /\b(?:t\.ex|bl\.a|m\.m|e\.g|i\.e)\.(?= |$)/giu;
// Treat the colon in familiar Swedish inflections like a hyphen for validation only.
const SWEDISH_INFLECTION = /(^| )(pdf|api|ai|pm):(s|(?:en|et|n|t|er|erna)s?)(?=[ ,.?]|$)/giu;
// Assistant aliases may be all letters. Other prefixed IDs contain a digit,
// unlike ordinary hyphenated words. Keep in sync with _SKETCH_ID in flows.py.
const RAW_ID =
  /[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|[a-f0-9]{16,}|\b(?:s\d+|assistant-[a-z0-9-]+|(?:step|flow|tool|model)-[a-z-]*\d[a-z0-9-]*)\b/i;

function plain(value: string, pattern: RegExp, limit: number): boolean {
  return (
    value.length <= limit * 2 &&
    Array.from(value).length <= limit &&
    pattern.test(value) &&
    !/\p{Default_Ignorable_Code_Point}/u.test(value) &&
    !value.endsWith(" ") &&
    !RAW_ID.test(value)
  );
}

/**
 * Read a single, final flow fence from a completed answer. A sketch is
 * plain display text, never a saved definition or an instruction to edit.
 * On any ambiguity leave the entire answer to the usual Markdown renderer.
 */
export function flowSketch(
  text: string,
  t: Translate
): { before: string; diagram: FlowDiagram } | null {
  const start = text.indexOf("```");
  if (start < 0 || (start > 0 && text[start - 1] !== "\n")) return null;
  const before = text.slice(0, start);
  if (AMBIGUOUS_PREFIX.test(before)) return null;

  // Twenty rows of 64 + 120 two-unit characters, 50 reads, CRLF and fences.
  let baseLength = text.length - start;
  if (baseLength > 7800) return null;
  const block = /^```flow\n([\s\S]+)\n```[ ]*(?:\n[ ]*)*$/u.exec(
    text.slice(start).replaceAll("\r\n", "\n")
  );
  if (!block) return null;
  const rows = block[1]!.split("\n");
  if (rows.length > MAX_STEPS) return null;

  const steps: SketchStep[] = [];
  for (const [index, row] of rows.entries()) {
    const match = ROW.exec(row);
    if (!match || Number(match[1]) !== index + 1) return null;
    const purpose = match[4];
    if (purpose !== undefined) {
      // A second delimiter is ambiguous even if the explanation would be omitted.
      if (purpose.includes("|") || purpose.includes("```")) return null;
      baseLength -= " | ".length + purpose.length;
    }
    steps.push({ name: match[2]!, sources: match[3]!.split(",").map(Number), purpose });
  }

  // The original block budget still applies outside the optional explanations.
  if (baseLength > 4096) return null;
  const diagram = sketchDiagram(steps, t);
  return diagram && { before, diagram };
}

type SketchStep = {
  name: string;
  sources: unknown[];
  purpose?: string;
  review?: boolean;
};

function isProposalStep(value: unknown): value is SketchStep {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const step = value as Record<string, unknown>;
  return (
    typeof step.name === "string" &&
    Array.isArray(step.sources) &&
    typeof step.purpose === "string" &&
    step.purpose.length > 0 &&
    (!("review" in step) || typeof step.review === "boolean") &&
    Object.keys(step).every((key) => ["name", "sources", "purpose", "review"].includes(key))
  );
}

/** A tool proposal must supply a purpose for every step, unlike older text sketches. */
export function proposalDiagram(steps: unknown, t: Translate): FlowDiagram | null {
  if (!Array.isArray(steps) || !steps.length || steps.length > MAX_STEPS) return null;
  const proposal: SketchStep[] = [];
  for (const step of steps) {
    if (!isProposalStep(step)) return null;
    proposal.push(step);
  }
  return sketchDiagram(proposal, t, true);
}

function safeExplanation(note: string, t: Translate, structured: boolean): string {
  if (note.length <= MAX_EXPLANATION * 2 && Array.from(note).length <= MAX_EXPLANATION) {
    const sentence = note.replace(SWEDISH_INFLECTION, "$1$2-$3");
    if (structured) {
      if (
        plain(note, PURPOSE, MAX_EXPLANATION) &&
        !POSSIBLE_REFERENCE.test(sentence.replace(ABBREVIATION, " "))
      )
        return note;
    } else {
      const legacy = sentence.replace(/ \(([\p{L}\p{M}\p{N} ,'’-]+)\)(?=[ ,.?]|$)/gu, " $1");
      if (plain(legacy, EXPLANATION, MAX_EXPLANATION)) return note;
    }
  }
  return t("flows_diagram_explanation_omitted");
}

function sketchDiagram(steps: SketchStep[], t: Translate, structured = false): FlowDiagram | null {
  const nodes: FlowDiagram["nodes"] = [
    { id: "material", kind: "source", lines: [t("flows_read_flow_input")] }
  ];
  const edges: FlowDiagram["edges"] = [];
  const names = new Set<string>();
  for (const [index, { name, sources, purpose, review }] of steps.entries()) {
    const order = index + 1;
    if (!plain(name, NAME, MAX_NAME)) return null;
    const key = name.normalize().toLowerCase().replace(/ +/g, " ");
    if (names.has(key)) return null;
    names.add(key);

    const id = `s${order}`;
    nodes.push({
      id,
      kind: "step",
      order,
      ...(purpose && { explanation: safeExplanation(purpose, t, structured) }),
      ...(review && { details: { review: t("flows_sketch_review") } }),
      lines: [t("flows_step_label_unnamed", { order }), name]
    });
    if (!sources.length) return null;
    if (edges.length + sources.length > MAX_EDGES || new Set(sources).size !== sources.length) {
      return null;
    }
    for (const source of sources) {
      if (typeof source !== "number" || !Number.isInteger(source) || source < 0 || source >= order)
        return null;
      edges.push({ source: source === 0 ? "material" : `s${source}`, target: id });
    }
  }

  return {
    title: t("flows_sketch_title"),
    description: t("flows_sketch_description"),
    nodes,
    edges
  };
}
