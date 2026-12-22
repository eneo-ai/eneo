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
  const row = 56;
  const gap = 16;
  const lane = (count: number) => (count ? 20 + 12 * (count - 1) : 0);
  const ports = Math.max(sources.length, targets.length);
  // Two lanes per side fit even at 320px. Reserve only the necessary
  // space for wider fans so the extra lines do not shrink the text.
  const left = lane(ports <= 2 ? ports : sources.length);
  const right = lane(ports <= 2 ? ports : targets.length);
  const x = MARGIN + left;
  const y = MARGIN + sources.length * (row + gap);
  const selected = items.get(id)!;
  const expanded = detailed && selected.kind === "step";
  const height = Math.max(expanded ? (narrow ? 144 : 116) : row, portSpan(ports));
  const nodes: Layout["nodes"] = [{ ...selected, x, y, width, height, row: !expanded }];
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
    width: x + width + right + MARGIN,
    height: y + height + targets.length * (row + gap) + MARGIN
  };
}
