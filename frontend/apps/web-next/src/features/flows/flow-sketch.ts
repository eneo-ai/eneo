import type { FlowDiagram } from "./flow-diagram";

type Translate = (key: string, values?: Record<string, string | number>) => string;

const MAX_STEPS = 20;
const MAX_NAME = 64;
const MAX_EDGES = 50;
// A fence inside a tilde block, HTML block or comment may be literal text.
const AMBIGUOUS_PREFIX = /~~~|<(?:[a-z][\w-]*(?:\s|\/?>)|[!?])/i;
const ROW = /^([1-9]\d?)\. (.+) <- ((?:0|[1-9]\d?)(?:, ?(?:0|[1-9]\d?))*)$/u;
const NAME = /^[\p{L}\p{N}][\p{L}\p{M}\p{N} ,()'’-]*$/u;
const RAW_ID =
  /[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|[a-f0-9]{16,}|\b(?:s\d+|(?:step|flow|assistant|tool|model)-[a-z0-9-]+)\b/i;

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

  // Bound work before splitting even a malformed block. Twenty rows of
  // 64 two-unit characters and 50 references fit with room to spare.
  if (text.length - start > 4096) return null;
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
    if (
      Array.from(name).length > MAX_NAME ||
      !NAME.test(name) ||
      /\p{Default_Ignorable_Code_Point}/u.test(name) ||
      name.endsWith(" ") ||
      RAW_ID.test(name)
    ) {
      return null;
    }
    const key = name.normalize().toLowerCase().replace(/ +/g, " ");
    if (names.has(key)) return null;
    names.add(key);

    const id = `s${order}`;
    nodes.push({
      id,
      kind: "step",
      order,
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
