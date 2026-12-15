import type { FlowDiagram } from "./flow-diagram";

/** A phone may fit only the centre node. Identify the arrows leaving the viewport. */
export function neighborhoodLine(view: FlowDiagram, id: string): string {
  const labels = new Map(view.nodes.map((node) => [node.id, node.order ?? node.lines[0]]));
  const neighbours = (end: "source" | "target") =>
    view.edges
      .filter((edge) => edge[end] === id)
      .map((edge) => labels.get(end === "source" ? edge.target : edge.source))
      .join(", ");
  return [neighbours("target"), labels.get(id), neighbours("source")].filter(Boolean).join(" → ");
}

/** Keep both directions visible without drawing links between neighbours. */
export function diagramNeighborhood(diagram: FlowDiagram, id: string, limit?: number): FlowDiagram {
  const { nodes, edges } = diagram;
  const order = new Map(nodes.map((node) => [node.id, node.order]));
  order.set("material", 0);
  order.set("delivery", nodes.filter((node) => node.kind === "step").length + 1);
  const distance = (edge: FlowDiagram["edges"][number]) => {
    const from = order.get(edge.source);
    const to = order.get(edge.target);
    return from === undefined || to === undefined ? 1 : Math.abs(to - from);
  };
  const nearest = (end: "source" | "target") =>
    edges.filter((edge) => edge[end] === id).sort((a, b) => distance(a) - distance(b));
  const sources = nearest("target");
  const targets = nearest("source");
  // Share the available rows, lending unused places to the other side.
  const inputs = limit ? Math.max(limit / 2, limit - targets.length) : 2;
  const outputs = limit ? limit - Math.min(inputs, sources.length) : 2;
  const selected = new Set([...sources.slice(0, inputs), ...targets.slice(0, outputs)]);
  const visible = new Set([id]);
  for (const edge of selected) visible.add(edge.source).add(edge.target);
  return {
    ...diagram,
    nodes: nodes.filter((node) => visible.has(node.id)),
    edges: edges.filter((edge) => selected.has(edge))
  };
}
