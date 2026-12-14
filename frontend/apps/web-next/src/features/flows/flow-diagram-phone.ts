import { getSmoothStepPath, Position } from "@xyflow/react";
import type { FlowDiagram } from "./flow-diagram";
import type { diagramLayout } from "./flow-diagram-layout";
import { MARGIN, portSpan } from "./flow-diagram-routes";

type Layout = ReturnType<typeof diagramLayout>;
type Link = FlowDiagram["edges"][number];

// On a phone four cards side by side shrink their text to a few pixels.
// Stack the neighbours, with separate inbound and outbound lanes. They
// meet at the selected card, never at the row next to them.
export function phoneStepLayout(
  view: FlowDiagram,
  id: string,
  narrow: boolean,
  detailed: boolean
): Layout {
  const sources = view.edges.filter((edge) => edge.target === id);
  const targets = view.edges.filter((edge) => edge.source === id);
  const items = new Map(view.nodes.map((node) => [node.id, node]));
  const width = narrow ? 190 : 232;
  const row = narrow ? 56 : 48;
  const gap = 8;
  const lane = (count: number) => (count ? 20 + 12 * (count - 1) : 0);
  const x = MARGIN + lane(sources.length);
  const y = MARGIN + sources.length * (row + gap);
  const content = detailed ? (narrow ? 144 : 116) : items.get(id)!.details?.review ? 96 : 72;
  const height = Math.max(content, portSpan(Math.max(sources.length, targets.length)));
  const nodes: Layout["nodes"] = [{ ...items.get(id)!, x, y, width, height, row: false }];
  const edges: Layout["edges"] = [];

  function connect(links: Link[], incoming: boolean) {
    const side = incoming ? Position.Left : Position.Right;
    const edgeX = incoming ? x : x + width;
    links.forEach((link, index) => {
      const neighbour = items.get(incoming ? link.source : link.target)!;
      const distance = incoming ? links.length - index : index + 1;
      const top = incoming ? y - distance * (row + gap) : y + height + gap + index * (row + gap);
      nodes.push({ ...neighbour, x, y: top, width, height: row, row: true });
      const stepY = y + (height * (links.length - index)) / (links.length + 1);
      const rowY = top + row / 2;
      const [path, labelX, labelY] = getSmoothStepPath({
        sourceX: edgeX,
        sourceY: incoming ? rowY : stepY,
        sourcePosition: side,
        targetX: edgeX,
        targetY: incoming ? stepY : rowY,
        targetPosition: side,
        offset: lane(distance),
        borderRadius: 9
      });
      edges.push({
        ...link,
        id: `${link.source}-${link.target}`,
        path,
        labelX,
        labelY,
        targetDepth: incoming ? y : top
      });
    });
  }
  connect(sources, true);
  connect(targets, false);
  return {
    direction: "TB",
    nodes,
    edges,
    width: x + width + lane(targets.length) + MARGIN,
    height: y + height + targets.length * (row + gap) + MARGIN
  };
}
