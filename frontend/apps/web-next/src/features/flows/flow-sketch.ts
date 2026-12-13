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
const RAW_ID =
  /[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|[a-f0-9]{16,}|\b(?:s\d+|(?:step|flow|assistant|tool|model)-[a-z0-9-]+)\b/i;

function plain(value: string, pattern: RegExp, limit: number): boolean {
  return (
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

  const nodes: FlowDiagram["nodes"] = [
    { id: "material", kind: "source", lines: [t("flows_read_flow_input")] }
  ];
  const edges: FlowDiagram["edges"] = [];
  const names = new Set<string>();
  for (const [index, row] of rows.entries()) {
    const order = index + 1;
    const match = ROW.exec(row);
    if (!match || Number(match[1]) !== order) return null;
    const name = match[2]!;
    if (!plain(name, NAME, MAX_NAME)) return null;
    const note = match[4];
    let explanation: string | undefined;
    if (note !== undefined) {
      // A second delimiter is ambiguous. A bad sentence alone should not
      // hide a valid diagram or silently disappear from the answer.
      if (note.includes("|") || note.includes("```")) return null;
      baseLength -= " | ".length + note.length;
      explanation = plain(note, EXPLANATION, MAX_EXPLANATION)
        ? note
        : t("flows_diagram_explanation_omitted");
    }
    const key = name.normalize().toLowerCase().replace(/ +/g, " ");
    if (names.has(key)) return null;
    names.add(key);

    const id = `s${order}`;
    nodes.push({
      id,
      kind: "step",
      order,
      ...(explanation && { explanation }),
      lines: [t("flows_step_label_unnamed", { order }), name]
    });
    const sources = match[3]!.split(",").map(Number);
    if (edges.length + sources.length > MAX_EDGES || new Set(sources).size !== sources.length) {
      return null;
    }
    for (const source of sources) {
      if (source >= order) return null;
      edges.push({ source: source === 0 ? "material" : `s${source}`, target: id });
    }
  }

  // The original block budget still applies outside the optional explanations.
  if (baseLength > 4096) return null;
  return {
    before,
    diagram: {
      title: t("flows_sketch_title"),
      description: t("flows_sketch_description"),
      nodes,
      edges
    }
  };
}
