import type { FlowDiagram } from "./flow-diagram";

/**
 * A read-only description. Pass the whole validated diagram from
 * flowDiagram or flowSketch, even when the canvas shows only a neighbourhood.
 * Keep the field list explicit so new view data never enters the download.
 */
export function diagramJson(diagram: FlowDiagram, kind: "proposal" | "configured"): string {
  const refs = new Map<string, string>();
  let sources = 0;
  const nodes = diagram.nodes.map((node) => {
    const ref =
      node.kind === "step"
        ? `step-${node.order}`
        : node.kind === "source"
          ? `source-${++sources}`
          : "delivery";
    refs.set(node.id, ref);
    const details = kind === "configured" ? node.details : undefined;
    return {
      ref,
      kind: node.kind,
      order: node.order,
      label: node.kind === "step" ? undefined : node.lines[0],
      input: details?.input,
      operation: details?.operation,
      output: details?.output,
      review: node.kind === "step" ? node.details?.review : undefined,
      connected_resources: details?.resources,
      external: details?.external
    };
  });
  const edges = diagram.edges.map((edge) => ({
    source: refs.get(edge.source),
    target: refs.get(edge.target),
    label: kind === "configured" ? edge.label : undefined
  }));
  return JSON.stringify(
    {
      schema_version: "eneo.flow.diagram.v1",
      kind,
      title: diagram.title,
      description: diagram.description,
      nodes,
      edges
    },
    null,
    2
  );
}

// Only the static image lacks a details panel. Give connected resources
// and HTTP sends space in the image without expanding the interactive cards.
export function diagramPicture(diagram: FlowDiagram, resourcesLabel: string): FlowDiagram {
  if (!diagram.nodes.some(({ details }) => details?.resources || details?.external)) return diagram;
  return {
    ...diagram,
    nodes: diagram.nodes.map((node) => {
      const { resources, external } = node.details ?? {};
      if (!resources && !external) return node;
      const lines = [...node.lines];
      if (external) lines.push(external);
      if (resources) lines.push(resourcesLabel, resources.join(", "));
      return { ...node, lines };
    })
  };
}

// The sketch parser supplies catalogue text, generated identifiers and step
// numbers. Only the screen may display model-written names and explanations.
export function withoutSketchNames(diagram: FlowDiagram): FlowDiagram {
  return {
    title: diagram.title,
    description: diagram.description,
    nodes: diagram.nodes.map(({ id, kind, order, lines, details }) => {
      // The parser converts the boolean review flag to a catalogue label.
      const review = kind === "step" && details?.review;
      return {
        id,
        kind,
        order,
        lines: review ? [lines[0]!, review] : [lines[0]!],
        ...(review && { details: { review } })
      };
    }),
    edges: diagram.edges.map(({ source, target }) => ({ source, target }))
  };
}
