import { Graph, layout, type EdgeLabel, type GraphLabel, type NodeLabel } from "@dagrejs/dagre";
import { getBezierPath, Position } from "@xyflow/react";
import { MODES, modeValue } from "@/theme/contrast-math";
import { eneoTheme } from "@/theme/eneo";
import type { FlowDiagram } from "./flow-diagram";

const NODE_WIDTH = 248;
const GAP = 40;
const MARGIN = 16;
const LINE_HEIGHT = 20;
const LABEL_WIDTH = 112;
const LABEL_HEIGHT = 24;

// Use the same breaks on screen and in the standalone image, without needing
// a canvas or the user's fonts. Split a long compound word by code point.
function wrap(text: string, limit: number): string[] {
  const lines: string[] = [];
  // Allow for wide capitals and full-width glyphs in user-provided labels.
  const weight = (c: string) =>
    /[MWw]|[^\u0000-\u024f]/u.test(c) ? 2 : /\p{Lu}/u.test(c) ? 1.25 : 1;
  let line = "";
  let used = 0;
  for (const word of text.trim().split(/\s+/)) {
    const letters = Array.from(word);
    const wordWidth = letters.reduce((total, c) => total + weight(c), 0);
    if (line && used + 1 + wordWidth > limit) {
      lines.push(line);
      line = "";
      used = 0;
    }
    if (line) {
      line += " ";
      used++;
    }
    for (const letter of letters) {
      const width = weight(letter);
      if (used + width > limit) {
        lines.push(line);
        line = "";
        used = 0;
      }
      line += letter;
      used += width;
    }
  }
  if (line) lines.push(line);
  return lines;
}

/** One set of geometry for the interactive view and its SVG export. */
export function diagramLayout(diagram: FlowDiagram, direction: "TB" | "LR" = "TB") {
  const vertical = direction === "TB";
  const axis = vertical ? "y" : "x";
  const cross = vertical ? "x" : "y";
  const graph = new Graph<GraphLabel, NodeLabel, EdgeLabel>().setGraph({
    rankdir: direction,
    nodesep: GAP,
    ranksep: 64,
    edgesep: 28,
    marginx: MARGIN,
    marginy: MARGIN
  });
  const boxes = diagram.nodes.map(({ id, kind, lines, details }) => {
    const wrapped = lines.flatMap((line) => wrap(line, 24));
    const text = wrapped.length * LINE_HEIGHT;
    const stepHeight = details?.review ? 116 : 88;
    const height = kind === "step" ? Math.max(stepHeight, text + 52) : Math.max(54, text + 28);
    graph.setNode(id, { width: NODE_WIDTH, height });
    return { id, kind, lines: wrapped, width: NODE_WIDTH, height };
  });
  for (const { source, target, label } of diagram.edges) {
    graph.setEdge(
      source,
      target,
      label ? { width: LABEL_WIDTH, height: LABEL_HEIGHT, labelpos: "c" } : {}
    );
  }
  // Sibling steps read across the rank in their configured order. Dagre
  // otherwise often reverses two parallel checks to optimise crossings.
  const steps = diagram.nodes.filter((node) => node.kind === "step");
  layout(graph, {
    constraints: steps.slice(1).map((node, index) => ({ left: steps[index]!.id, right: node.id }))
  });
  // Keep Dagre's ranks and order. Center each rank as a group, reserving
  // equal space for siblings even when their names wrap differently.
  const ranks = new Map<number, typeof boxes>();
  const depth = (id: string) => graph.node(id)[axis]!;
  const across = (id: string) => graph.node(id)[cross]!;
  for (const box of boxes) {
    const rank = ranks.get(depth(box.id)) ?? [];
    rank.push(box);
    ranks.set(depth(box.id), rank);
  }
  const slots = new Map<string, number>();
  let span = 0;
  for (const rank of ranks.values()) {
    rank.sort((a, b) => across(a.id) - across(b.id));
    const height = Math.max(...rank.map((box) => box.height));
    const pitch = (vertical ? NODE_WIDTH : height) + GAP;
    span = Math.max(span, rank.length * pitch - GAP);
    rank.forEach((box, index) => {
      if (box.kind === "step") box.height = height;
      slots.set(box.id, (index - (rank.length - 1) / 2) * pitch);
    });
  }
  // Only straighten a long edge through an open lane. Labels and detours
  // need the space allocated to them by Dagre, so retain its layout intact.
  const centered = diagram.edges.every(({ source, target, label }) => {
    if (label) return false;
    if (graph.edge(source, target).points!.length === 3) return true;
    const lane = slots.get(source)!;
    return (
      lane === slots.get(target) &&
      boxes.every(
        (box) =>
          depth(box.id) <= depth(source) ||
          depth(box.id) >= depth(target) ||
          Math.abs(slots.get(box.id)! - lane) >= (vertical ? box.width : box.height) / 2 + 12
      )
    );
  });
  const nodes = boxes.map((box) => {
    const center = graph.node(box.id);
    if (centered) center[cross] = MARGIN + span / 2 + slots.get(box.id)!;
    // In a routed LR layout, growing boxes vertically could cover a detour.
    if (centered || vertical) center.height = box.height;
    else box.height = center.height;
    return { ...box, x: center.x! - box.width / 2, y: center.y! - box.height / 2 };
  });
  // Separate arrowheads on a shared face, in the order of the other ends.
  const port = (id: string, neighbors: string[], other: string) => {
    if (!centered || neighbors.length < 2) return 0;
    const side = Math.sign(across(other) - across(id));
    if (!side) return 0;
    const group = neighbors
      .filter((node) => Math.sign(across(node) - across(id)) === side)
      .sort((a, b) => side * (across(a) - across(b)));
    return (side * (group.indexOf(other) + 1) * (vertical ? 40 : 16)) / group.length;
  };
  const edges = diagram.edges.map((edge) => {
    const { source, target } = edge;
    const from = graph.node(source);
    const to = graph.node(target);
    const route = graph.edge(source, target);
    const start = port(source, graph.successors(source)!, target);
    const end = port(target, graph.predecessors(target)!, source);
    const sourceX = from.x! + (vertical ? start : from.width / 2);
    const sourceY = from.y! + (vertical ? from.height / 2 : start);
    const targetX = to.x! + (vertical ? end : -to.width / 2);
    const targetY = to.y! + (vertical ? -to.height / 2 : end);
    const direct = centered || (route.points!.length === 3 && !edge.label);
    const path = direct
      ? getBezierPath({
          sourceX,
          sourceY,
          sourcePosition: vertical ? Position.Bottom : Position.Right,
          targetX,
          targetY,
          targetPosition: vertical ? Position.Top : Position.Left
        })[0]
      : [
          `M${sourceX},${sourceY}`,
          `L${sourceX + (vertical ? 0 : 12)},${sourceY + (vertical ? 12 : 0)}`,
          ...route.points!.slice(1, -1).map(({ x, y }) => `L${x},${y}`),
          `L${targetX - (vertical ? 0 : 12)},${targetY - (vertical ? 12 : 0)}`,
          `L${targetX},${targetY}`
        ].join(" ");
    return {
      ...edge,
      id: `${source}-${target}`,
      path,
      targetDepth: depth(target),
      labelX: route.x ?? (sourceX + targetX) / 2,
      labelY: route.y ?? (sourceY + targetY) / 2
    };
  });
  return {
    direction,
    width: centered && vertical ? span + 2 * MARGIN : graph.graph().width!,
    height: centered && !vertical ? span + 2 * MARGIN : graph.graph().height!,
    nodes,
    edges
  };
}

function xml(value: string) {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&apos;");
}

// A downloaded image has no app stylesheet and needs a stable paper colour.
function light(token: keyof typeof eneoTheme.tokens) {
  return modeValue(eneoTheme.tokens[token]!, MODES[0]);
}

const paper = light("--color-background-surface");
const ink = light("--color-text-primary");
const connector = light("--color-text-secondary");
const palette = {
  source: { fill: light("--color-background-blue"), stroke: light("--color-text-blue") },
  step: { fill: light("--color-background-muted"), stroke: connector },
  delivery: { fill: light("--color-background-green"), stroke: light("--color-text-green") }
};

type DiagramLayout = ReturnType<typeof diagramLayout>;

// Keep a selected step readable as the canvas changes size. The overview
// and playback (both endpoints of each path) have their own framing.
export function diagramFocus(
  nodes: { id: string }[] | undefined,
  geometry: Pick<DiagramLayout, "width" | "height">,
  width: number,
  height: number
) {
  return nodes?.length === 1 && geometry.width <= width && geometry.height <= height
    ? undefined
    : nodes;
}

// Follow the actual data path. Parallel inputs arrive together, and a
// delivery can feed a final sending step even though it has no step number.
export function diagramTrace({ edges }: DiagramLayout, selected: string | null) {
  const lines = selected
    ? edges.filter((edge) => edge.source === selected || edge.target === selected)
    : edges;
  const depth = (line: (typeof lines)[number]) =>
    selected ? Number(line.source === selected) : line.targetDepth;
  const levels = [...new Set(lines.map(depth))].sort((a, b) => a - b);
  const ranks = new Map(levels.map((level, index) => [level, index]));
  // A short chain gets time for each hop. Bound the total for a long one.
  const duration = 640;
  const interval = Math.min(duration, 1800 / Math.max(1, levels.length - 1));
  const paths = lines.map((line) => ({
    id: line.id,
    path: line.path,
    delay: ranks.get(depth(line))! * interval
  }));
  const endpoints = new Set(lines.flatMap(({ source, target }) => [source, target]));
  const nodes = selected ? Array.from(endpoints, (id) => ({ id })) : undefined;
  return {
    paths,
    nodes,
    duration,
    end: paths.length ? duration + interval * (levels.length - 1) : 0
  };
}

function svgNode({ kind, x, y, width, height, lines }: DiagramLayout["nodes"][number]) {
  const { fill, stroke } = palette[kind];
  const baseline = y + (height - lines.length * LINE_HEIGHT) / 2 + 15;
  const text = lines.map(
    (line, index) =>
      `<text x="${x + width / 2}" y="${baseline + index * LINE_HEIGHT}" font-size="${index ? 14 : 16}" font-weight="${index ? 400 : 700}">${xml(line)}</text>`
  );
  return [
    `<rect x="${x}" y="${y}" width="${width}" height="${height}" rx="10" fill="${fill}" stroke="${stroke}" stroke-width="1.5"/>`,
    ...text
  ].join("\n");
}

/** Self-contained SVG. The title and reading key travel with the diagram. */
export function diagramSvg(diagram: FlowDiagram, geometry: DiagramLayout): string {
  const width = Math.max(496, Math.ceil(geometry.width) + 32);
  const title = wrap(diagram.title, Math.min(64, Math.floor((width - 56) / 13)));
  const description = wrap(diagram.description, Math.min(84, Math.floor((width - 56) / 9)));
  const captionY = 32 + title.length * 28;
  const graphY = captionY + description.length * LINE_HEIGHT + 12;
  const height = graphY + Math.ceil(geometry.height) + 16;
  const { nodes, edges } = geometry;
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-labelledby="title description" font-family="Figtree, Arial, sans-serif" font-size="14" text-anchor="middle" fill="${ink}">`,
    `<title id="title">${xml(diagram.title)}</title>`,
    `<desc id="description">${xml(diagram.description)}</desc>`,
    `<defs><marker id="arrow" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" refX="10" refY="5" orient="auto"><path d="M 0 0 L 10 5 L 0 10 Z" fill="${connector}"/></marker></defs>`,
    `<rect width="${width}" height="${height}" fill="${paper}"/>`,
    ...title.map(
      (line, i) =>
        `<text x="${width / 2}" y="${40 + i * 28}" font-size="20" font-weight="700">${xml(line)}</text>`
    ),
    ...description.map(
      (line, i) =>
        `<text x="${width / 2}" y="${captionY + i * LINE_HEIGHT}" fill="${connector}">${xml(line)}</text>`
    ),
    `<g transform="translate(${(width - geometry.width) / 2} ${graphY})">`,
    ...edges.map(
      ({ path }) =>
        `<path d="${xml(path)}" fill="none" stroke="${connector}" stroke-width="2" stroke-linejoin="round" marker-end="url(#arrow)"/>`
    ),
    ...edges.flatMap(({ label, labelX, labelY }) =>
      label
        ? [
            `<rect x="${labelX - LABEL_WIDTH / 2}" y="${labelY - LABEL_HEIGHT / 2}" width="${LABEL_WIDTH}" height="${LABEL_HEIGHT}" fill="${paper}"/>`,
            `<text x="${labelX}" y="${labelY + 5}">${xml(label)}</text>`
          ]
        : []
    ),
    ...nodes.map(svgNode),
    "</g></svg>"
  ].join("\n");
}
