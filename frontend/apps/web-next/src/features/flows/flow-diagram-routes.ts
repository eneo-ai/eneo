import { getBezierPath, getStraightPath, Position } from "@xyflow/react";
import type { FlowDiagram } from "./flow-diagram";

export const RANK_GAP = 64;
export const MARGIN = 16;
export const LABEL_WIDTH = 112;
export const LABEL_HEIGHT = 24;
const PORT_GAP = 18;
const CLEARANCE = 20;

// Work along the direction of travel. A rank includes the space beside its
// shorter cards, so a connection never bends across a taller neighbour.
export type DiagramBand = { center: number; span: number; start: number; end: number };
type Link = FlowDiagram["edges"][number];
type Port = { cross: number };

export function portSpan(count: number) {
  return 32 + PORT_GAP * (count - 1);
}

// The nearest free line through *all* intervening ranks. Two bypasses may
// reuse a lane once the first has arrived, but not while their bends overlap.
function reserve(lanes: DiagramBand[], from: DiagramBand, to: DiagramBand, span: number) {
  const preferred = (from.center + to.center) / 2;
  const blocked = lanes
    .filter((lane) => lane.start < to.start && lane.end > from.end)
    .map((lane) => {
      const room = (lane.span + span) / 2 + CLEARANCE;
      return { low: lane.center - room, high: lane.center + room };
    })
    .sort((a, b) => a.low - b.low);
  let left = preferred;
  let right = preferred;
  for (const { low, high } of blocked) if (low < right && right < high) right = high;
  for (let i = blocked.length - 1; i >= 0; i--) {
    const { low, high } = blocked[i]!;
    if (low < left && left < high) left = low;
  }
  const center = preferred - left <= right - preferred ? left : right;
  lanes.push({ start: from.end, end: to.start, center, span });
  return center;
}

function placePorts(card: DiagramBand, ordered: Port[]) {
  ordered.sort((a, b) => a.cross - b.cross);
  const straight = ordered.findIndex((port) => port.cross === card.center);
  const mid = (ordered.length - 1) / 2;
  const room = card.span / 2 - 16;
  const offset =
    straight >= 0 && Math.max(straight, 2 * mid - straight) * PORT_GAP <= room ? straight : mid;
  // Keep the main line straight if there is room on both sides of it.
  const pitch = Math.min(
    Math.max(PORT_GAP, card.span / 4),
    room / Math.max(0.5, offset, 2 * mid - offset)
  );
  ordered.forEach((port, i) => {
    port.cross = card.center + (i - offset) * pitch;
  });
}

export function routeConnections(
  edges: Link[],
  cards: Map<string, DiagramBand>,
  vertical: boolean
) {
  const lanes: DiagramBand[] = [...cards.values()];
  const inputs = new Map<DiagramBand, Port[]>();
  const outputs = new Map<DiagramBand, Port[]>();
  function attach(side: Map<DiagramBand, Port[]>, card: DiagramBand, cross: number) {
    const port = { cross };
    const group = side.get(card) ?? [];
    group.push(port);
    side.set(card, group);
    return port;
  }
  const connections = edges.map((edge) => ({
    edge,
    from: cards.get(edge.source)!,
    to: cards.get(edge.target)!
  }));
  // Nest short bypasses inside long ones at a shared destination, without
  // changing the order in which the connections are read or drawn.
  const distance = ({ from, to }: (typeof connections)[number]) => to.start - from.end;
  const corridors = new Map<Link, number>();
  for (const link of connections.toSorted((a, b) => distance(a) - distance(b))) {
    if (distance(link) <= RANK_GAP) continue;
    const span = link.edge.label ? (vertical ? LABEL_WIDTH : LABEL_HEIGHT) : 0;
    corridors.set(link.edge, reserve(lanes, link.from, link.to, span));
  }
  const routes = connections.map(({ edge, from, to }) => {
    const lane = corridors.get(edge);
    return {
      edge,
      from,
      to,
      lane,
      exit: attach(outputs, from, lane ?? to.center),
      entry: attach(inputs, to, lane ?? from.center)
    };
  });
  for (const side of [inputs, outputs]) {
    for (const [card, ports] of side) placePorts(card, ports);
  }
  const middle =
    MARGIN + Math.max(0, ...lanes.map((lane) => Math.abs(lane.center) + lane.span / 2));
  const xy = (cross: number, depth: number) =>
    vertical ? { x: middle + cross, y: depth } : { x: depth, y: middle + cross };
  const point = (cross: number, depth: number) => {
    const { x, y } = xy(cross, depth);
    return `${x},${y}`;
  };
  const lines = routes.map(({ edge, from, to, lane, exit, entry }) => {
    const a = exit.cross,
      b = entry.cross;
    const start = from.end,
      end = to.start;
    const source = xy(a, start),
      target = xy(b, end);
    const first = from.end + RANK_GAP,
      last = to.start - RANK_GAP;
    // Labels belong to the gap reserved just before their destination.
    // Midway along a bypass, another arrow can turn across the text.
    const label = xy(
      lane ?? (a + b) / 2,
      edge.label ? last - (vertical ? LABEL_HEIGHT : LABEL_WIDTH) / 2 : (start + end) / 2
    );
    // Match React Flow's vertical/horizontal tangents at each end of the
    // corridor. One continuous subpath keeps the arrow and pulse in sync.
    const endpoints = {
      sourceX: source.x,
      sourceY: source.y,
      targetX: target.x,
      targetY: target.y
    };
    let path: string;
    if (a === b && (lane === undefined || a === lane)) {
      [path] = getStraightPath(endpoints);
    } else if (lane === undefined) {
      [path] = getBezierPath({
        ...endpoints,
        sourcePosition: vertical ? Position.Bottom : Position.Right,
        targetPosition: vertical ? Position.Top : Position.Left
      });
    } else {
      const out = start + RANK_GAP / 2;
      const into = end - RANK_GAP / 2;
      path = [
        `M${point(a, start)}`,
        `C${point(a, out)} ${point(lane, out)} ${point(lane, first)}`,
        `L${point(lane, last)}`,
        `C${point(lane, into)} ${point(b, into)} ${point(b, end)}`
      ].join(" ");
    }
    return {
      ...edge,
      id: `${edge.source}-${edge.target}`,
      path,
      targetDepth: to.start,
      labelX: label.x,
      labelY: label.y
    };
  });
  return { middle, edges: lines };
}
