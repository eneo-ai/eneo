import { Graph, layout, type EdgeLabel, type GraphLabel, type NodeLabel } from "@dagrejs/dagre";
import {
  type DiagramBand,
  MARGIN,
  LABEL_WIDTH,
  LABEL_HEIGHT,
  RANK_GAP,
  portSpan,
  routeConnections
} from "./flow-diagram-routes";
import { MODES, modeValue } from "@/theme/contrast-math";
import { eneoTheme } from "@/theme/eneo";
import type { FlowDiagram } from "./flow-diagram";

const LINE_HEIGHT = 20;

// The overview has a short title, the step view has room for formats.
// The standard layout also fits the complete, wrapped text of an export.
const cardSizes = {
  step: { width: 304, step: 116, other: 64 },
  TB: { width: 192, step: 176, other: 160 },
  LR: { width: 144, step: 192, other: 110 }
};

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
export function diagramLayout(
  diagram: FlowDiagram,
  direction: "TB" | "LR" = "TB",
  scope: "standard" | "step" | "overview" = "standard"
) {
  const card = scope === "standard" ? null : cardSizes[scope === "overview" ? direction : "step"];
  const cardWidth = card?.width ?? 248;
  const gap = scope === "step" ? 20 : 40;
  const vertical = direction === "TB";
  const axis = vertical ? "y" : "x";
  const cross = vertical ? "x" : "y";
  const graph = new Graph<GraphLabel, NodeLabel, EdgeLabel>().setGraph({
    rankdir: direction,
    nodesep: gap,
    ranksep: RANK_GAP,
    edgesep: 28,
    marginx: MARGIN,
    marginy: MARGIN
  });
  const boxes = diagram.nodes.map(({ id, kind, lines, details }) => {
    const wrapped = lines.flatMap((line) => wrap(line, 24));
    const text = wrapped.length * LINE_HEIGHT;
    const stepHeight = details?.review ? 116 : 88;
    const natural = kind === "step" ? Math.max(stepHeight, text + 52) : Math.max(54, text + 28);
    const height = card ? card[kind === "step" ? "step" : "other"] : natural;
    graph.setNode(id, { width: cardWidth, height });
    return { id, kind, lines: wrapped, width: cardWidth, height, row: false };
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
  // Dagre orders the real cards. Its invisible waypoints must not push
  // a chain of steps alternately to the left and right.
  const ranks = new Map<number, typeof boxes>();
  for (const box of boxes) {
    const depth = graph.node(box.id)[axis]!;
    const rank = ranks.get(depth) ?? [];
    rank.push(box);
    ranks.set(depth, rank);
  }
  const labeled = new Set(diagram.edges.filter((e) => e.label).map((e) => e.target));
  const cards = new Map<string, DiagramBand>();
  let cursor = MARGIN;
  for (const [, rank] of [...ranks].sort(([a], [b]) => a - b)) {
    rank.sort((a, b) => graph.node(a.id)[cross]! - graph.node(b.id)[cross]!);
    const capacity = Math.max(
      ...rank.map(({ id }) =>
        portSpan(Math.max(graph.inEdges(id)!.length, graph.outEdges(id)!.length))
      )
    );
    // Keep a tall fan of sources from shrinking the whole selection to fit.
    // Neighbours share the phone row. The centre keeps its full details.
    const crowded = scope === "step" && rank.length >= 3;
    const rows = crowded && !vertical;
    const width = Math.max(crowded && vertical ? 192 : cardWidth, vertical ? capacity : 0);
    const height = rows
      ? Math.max(48, capacity)
      : Math.max(...rank.map((box) => box.height), vertical ? 0 : capacity);
    const span = vertical ? width : height;
    // Leave enough uninterrupted line for an HTTP header label even when
    // both endpoints are adjacent. Other edges use the same gap.
    if (rank.some((box) => labeled.has(box.id)))
      cursor += RANK_GAP + (vertical ? LABEL_HEIGHT : LABEL_WIDTH);
    const end = cursor + (vertical ? height : width);
    rank.forEach((box, i) => {
      box.width = width;
      box.height = height;
      box.row = rows;
      const center = (i - (rank.length - 1) / 2) * (span + (rows ? 8 : gap));
      cards.set(box.id, { center, span, start: cursor, end });
    });
    cursor = end + RANK_GAP;
  }
  const { middle, edges } = routeConnections(diagram.edges, cards, vertical);
  const nodes = boxes.map((box) => {
    const { center, span, start } = cards.get(box.id)!;
    const side = middle + center - span / 2;
    return { ...box, x: vertical ? side : start, y: vertical ? start : side };
  });
  const size = Math.max(2 * MARGIN, cursor - RANK_GAP + MARGIN);
  return {
    direction,
    width: vertical ? 2 * middle : size,
    height: vertical ? size : 2 * middle,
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

// React Flow's fitView measures cards only. A bypass (or its label) can
// extend beyond the outermost card even on a short, single-column flow.
export function diagramBounds(geometry: DiagramLayout, nodes?: { id: string }[]) {
  if (!nodes?.length) {
    return {
      x: MARGIN,
      y: MARGIN,
      width: geometry.width - 2 * MARGIN,
      height: geometry.height - 2 * MARGIN
    };
  }
  const ids = new Set(nodes.map(({ id }) => id));
  const boxes = geometry.nodes.filter(({ id }) => ids.has(id));
  let x = Math.min(...boxes.map((box) => box.x));
  let y = Math.min(...boxes.map((box) => box.y));
  let right = Math.max(...boxes.map((box) => box.x + box.width));
  let bottom = Math.max(...boxes.map((box) => box.y + box.height));
  for (const edge of geometry.edges) {
    if (!ids.has(edge.source) || !ids.has(edge.target)) continue;
    const dx = edge.label ? LABEL_WIDTH / 2 : 0;
    const dy = edge.label ? LABEL_HEIGHT / 2 : 0;
    x = Math.min(x, edge.labelX - dx);
    right = Math.max(right, edge.labelX + dx);
    y = Math.min(y, edge.labelY - dy);
    bottom = Math.max(bottom, edge.labelY + dy);
  }
  return { x, y, width: right - x, height: bottom - y };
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
