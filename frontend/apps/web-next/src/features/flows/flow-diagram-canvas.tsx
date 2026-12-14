import {
  Background,
  BackgroundVariant,
  ReactFlow,
  MarkerType,
  Handle,
  Position,
  BaseEdge,
  MiniMap,
  ViewportPortal,
  useReactFlow,
  useViewportStore,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  type ReactFlowInstance
} from "@xyflow/react";
import { Inbox, PackageCheck, UserRoundCheck } from "lucide-react";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import { HANDHELD_QUERY } from "@/lib/hooks/use-media-match";
import { memo, useEffect, useEffectEvent, useMemo, useRef, useState, type RefObject } from "react";
import { useTranslations } from "use-intl";
import type { FlowDiagram } from "./flow-diagram";
import { diagramFocus, type diagramTrace, type diagramLayout } from "./flow-diagram-layout";
import "@xyflow/react/dist/base.css";
import "./flow-diagram.css";

type Geometry = ReturnType<typeof diagramLayout>;
type Playback = ReturnType<typeof diagramTrace>;
type Item = FlowDiagram["nodes"][number];
type SketchLinks = { from?: string; to?: string };
type Box = Node<
  {
    item: Item;
    name?: string;
    active: boolean;
    detailed: boolean;
    vertical: boolean;
    links?: SketchLinks;
  },
  "box"
>;
type Line = Edge<{ line: Geometry["edges"][number]; active: boolean }, "line">;
export type DiagramCamera = ReactFlowInstance<Box, Line>;

const StepBox = memo(function StepBox({ data }: NodeProps<Box>) {
  const { item, name, active, detailed, vertical } = data;
  const { details, kind, lines } = item;
  const t = useTranslations();
  const input = details?.compactInput ?? details?.input ?? data.links?.from;
  const output = details?.output ?? data.links?.to;
  const title = name || (data.links ? lines[1] : details?.operation) || lines[0];
  const expanded = active || detailed;
  const operation = expanded && title !== details?.operation ? details?.operation : undefined;
  return (
    <div className="flow-map-box" data-kind={kind} data-active={active}>
      <Handle
        type="target"
        position={vertical ? Position.Top : Position.Left}
        isConnectable={false}
      />
      {kind === "step" ? (
        <>
          <div className="flex min-w-0 items-center gap-3">
            <span className="flow-map-number">{item.order}</span>
            {operation ? (
              <div className="min-w-0">
                <strong className="block truncate">{title}</strong>
                <span className="text-ax-text-secondary block truncate text-sm">{operation}</span>
              </div>
            ) : (
              <strong className="line-clamp-2 min-w-0 text-balance break-words hyphens-auto [hyphenate-limit-chars:12_4_4]">
                {title}
              </strong>
            )}
            {details?.review && !data.links && (
              <span className="text-ax-text-secondary shrink-0" title={details.review}>
                <UserRoundCheck aria-hidden />
                <span className="sr-only">{details.review}</span>
              </span>
            )}
          </div>
          {data.links && details?.review && (
            <div className="text-ax-text-secondary flex items-center gap-1.5 text-sm">
              <UserRoundCheck aria-hidden />
              {details.review}
            </div>
          )}
          {expanded && (input || output) && (
            <dl className="flow-map-format">
              {input && (
                <div>
                  <dt>
                    {t(data.links ? "flows_diagram_from_short" : "flows_diagram_input_short")}
                  </dt>
                  <dd>{input}</dd>
                </div>
              )}
              {output && (
                <div data-output>
                  <dt>{t(data.links ? "flows_diagram_to_short" : "flows_diagram_output_short")}</dt>
                  <dd>{output}</dd>
                </div>
              )}
            </dl>
          )}
        </>
      ) : (
        <>
          {kind === "source" ? <Inbox aria-hidden /> : <PackageCheck aria-hidden />}
          <strong>{lines[0]}</strong>
        </>
      )}
      <Handle
        type="source"
        position={vertical ? Position.Bottom : Position.Right}
        isConnectable={false}
      />
    </div>
  );
});

function Connection({ data, markerEnd }: EdgeProps<Line>) {
  if (!data) return null;
  const { line, active } = data;
  return (
    <BaseEdge
      path={line.path}
      label={line.label}
      labelX={line.labelX}
      labelY={line.labelY}
      labelStyle={{ fill: "var(--color-text-primary)", fontSize: 14 }}
      labelBgStyle={{ fill: "var(--color-background-surface)" }}
      markerEnd={markerEnd}
      interactionWidth={0}
      className={active ? "flow-map-current" : undefined}
    />
  );
}

// One transient layer in the same viewport. Playing a trace never replaces
// the underlying graph, and finishing it leaves no animated paths behind.
function Trace({ trace, setPlaying }: { trace: Playback; setPlaying: (playing: boolean) => void }) {
  const { paths, duration, end } = trace;
  useEffect(() => {
    const timer = window.setTimeout(() => setPlaying(false), end);
    return () => window.clearTimeout(timer);
  }, [end, setPlaying]);

  return (
    <ViewportPortal>
      <svg
        aria-hidden="true"
        width="1"
        height="1"
        className="pointer-events-none absolute overflow-visible"
      >
        {paths.map(({ id, path, delay }) => (
          <path
            key={id}
            d={path}
            pathLength={1}
            className="flow-map-pulse"
            style={{ animationDelay: delay + "ms", animationDuration: duration + "ms" }}
          />
        ))}
      </svg>
    </ViewportPortal>
  );
}

const nodeTypes = { box: StepBox };
const edgeTypes = { line: Connection };
const standardFit = { padding: { x: "14px", top: "16px", bottom: "52px" }, maxZoom: 1.15 } as const;
const largeFit = { ...standardFit, maxZoom: 1.6 } as const;

export function useDiagramFit() {
  // Leave room for manual zoom. React Flow still scales down to fit long paths.
  return useMediaQuery("(width >= 144rem)") ? largeFit : standardFit;
}
type DiagramFit = typeof standardFit | typeof largeFit;
// Undefined is the overview. A step adapts to available space; playback stays fixed.
export type DiagramFrame = "manual" | Playback["nodes"];

// The dialog can resize after an orientation change. Use the measured canvas,
// without subscribing to each frame of panning. A manual view keeps the same
// world point in the centre and the same zoom when the window changes size.
function RefitOnResize({
  fit,
  frameRef,
  geometry,
  compact
}: {
  fit: DiagramFit;
  frameRef: RefObject<DiagramFrame>;
  geometry: Geometry;
  compact: boolean;
}) {
  const handheld = useMediaQuery(HANDHELD_QUERY);
  const width = useViewportStore((state) => state.width);
  const height = useViewportStore((state) => state.height);
  const previous = useRef<{
    width: number;
    height: number;
    windowHeight: number;
    fit: DiagramFit;
  } | null>(null);
  const camera = useReactFlow<Box, Line>();
  const resize = useEffectEvent((dx: number, dy: number) => {
    // Mobile browser controls can change height without a rotation.
    if (handheld && !dx) return;
    const frame = frameRef.current;
    if (frame === "manual") {
      if (!dx && !dy) return;
      const { x, y, zoom } = camera.getViewport();
      void camera.setViewport({ x: x + dx / 2, y: y + dy / 2, zoom });
    } else {
      const nodes = compact ? frame : diagramFocus(frame, geometry, width, height);
      void camera.fitView({ ...fit, nodes });
    }
  });
  useEffect(() => {
    if (!width || !height) return;
    const before = previous.current;
    const windowHeight = window.innerHeight;
    previous.current = { width, height, windowHeight, fit };
    // A direction change remounts this canvas. The details can also change
    // height after selection without changing the window size.
    const step = frameRef.current?.length === 1;
    if (!before) {
      if (step && !compact) resize(width, height);
      return;
    }
    if (
      width !== before.width ||
      windowHeight !== before.windowHeight ||
      fit !== before.fit ||
      (step && !compact && height !== before.height)
    )
      resize(width - before.width, height - before.height);
  }, [width, height, fit, compact, frameRef]);
  return null;
}

const marker = {
  type: MarkerType.ArrowClosed,
  markerUnits: "userSpaceOnUse",
  width: 32,
  height: 32,
  color: "var(--color-text-secondary)"
};
const currentMarker = { ...marker, color: "var(--color-text-accent)" };

export function DiagramCanvas({
  diagram,
  geometry,
  names,
  selected,
  detailed,
  trace,
  setPlaying,
  reduced,
  camera: cameraRef,
  frameRef,
  show,
  clear,
  wide,
  compact,
  fit,
  start
}: {
  diagram: FlowDiagram;
  geometry: Geometry;
  names?: Map<string, string>;
  selected: string | null;
  detailed: boolean;
  trace: Playback | null;
  setPlaying: (playing: boolean) => void;
  reduced: boolean;
  camera: RefObject<DiagramCamera | null>;
  frameRef: RefObject<DiagramFrame>;
  show: (id: string) => void;
  clear: () => void;
  wide: boolean;
  compact: boolean;
  fit: DiagramFit;
  start?: string;
}) {
  const t = useTranslations();
  // A proposal has relationships, not confirmed file formats. Count the
  // complete sketch even when only a neighbourhood is drawn.
  const links = useMemo(() => {
    if (names) return;
    const refs = new Map(
      diagram.nodes.map((n) => [
        n.id,
        n.kind === "source" ? t("flows_diagram_material_short") : n.lines[0]
      ])
    );
    const result = new Map<string, SketchLinks>();
    for (const node of diagram.nodes) {
      if (node.kind !== "step") continue;
      const incoming = diagram.edges.filter((edge) => edge.target === node.id);
      const outgoing = diagram.edges.filter((edge) => edge.source === node.id);
      result.set(node.id, {
        from:
          incoming.length > 1
            ? t("flows_diagram_link_sources", { count: incoming.length })
            : refs.get(incoming[0]!.source),
        to:
          outgoing.length > 1
            ? t("flows_diagram_link_steps", { count: outgoing.length })
            : outgoing.length
              ? refs.get(outgoing[0]!.target)
              : undefined
      });
    }
    return result;
  }, [names, diagram, t]);
  const byId = useMemo(() => new Map(diagram.nodes.map((n) => [n.id, n])), [diagram]);
  const boxes = useMemo<Box[]>(
    () =>
      geometry.nodes.map((box) => ({
        id: box.id,
        type: "box",
        position: { x: box.x, y: box.y },
        width: box.width,
        height: box.height,
        data: {
          item: byId.get(box.id)!,
          name: names?.get(box.id),
          links: links?.get(box.id),
          active: false,
          detailed,
          vertical: geometry.direction === "TB"
        }
      })),
    [geometry, byId, names, links, detailed]
  );
  const lines = useMemo<Line[]>(
    () =>
      geometry.edges.map((line) => {
        const label = t("flows_diagram_connection", {
          source: byId.get(line.source)!.lines[0]!,
          target: byId.get(line.target)!.lines[0]!
        });
        return {
          id: line.id,
          type: "line",
          source: line.source,
          target: line.target,
          ariaLabel: line.label ? label + " · " + line.label : label,
          markerEnd: marker,
          data: { line, active: false }
        };
      }),
    [geometry, byId, t]
  );
  // React Flow can reuse unchanged nodes and connections by reference.
  const nodes = useMemo(
    () =>
      selected
        ? boxes.map((box) =>
            box.id === selected ? { ...box, data: { ...box.data, active: true } } : box
          )
        : boxes,
    [boxes, selected]
  );
  const edges = useMemo(
    () =>
      selected
        ? lines.map((edge) =>
            edge.source === selected || edge.target === selected
              ? { ...edge, markerEnd: currentMarker, data: { ...edge.data!, active: true } }
              : edge
          )
        : lines,
    [lines, selected]
  );
  // Selection uses the camera. Do not overwrite its pending fit on re-render.
  const [initialFit] = useState(() => ({ ...fit, nodes: start ? [{ id: start }] : undefined }));
  return (
    <ReactFlow<Box, Line>
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      fitView
      fitViewOptions={initialFit}
      zoomOnDoubleClick={!reduced}
      minZoom={0.01}
      maxZoom={2}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      nodesFocusable={false}
      edgesFocusable={false}
      deleteKeyCode={null}
      onInit={(instance) => {
        if (compact || frameRef.current?.length !== 1) frameRef.current = initialFit.nodes;
        cameraRef.current = instance;
      }}
      onMove={(event) => {
        if (event) frameRef.current = "manual";
      }}
      onNodeClick={(_, node) => show(node.id)}
      onPaneClick={clear}
      aria-label={diagram.title}
    >
      <RefitOnResize fit={fit} frameRef={frameRef} geometry={geometry} compact={compact} />
      {trace && <Trace trace={trace} setPlaying={setPlaying} />}
      <Background
        variant={BackgroundVariant.Dots}
        gap={22}
        size={1.7}
        color="var(--color-border-emphasized)"
      />
      {wide && nodes.length > 12 && (
        <MiniMap<Box>
          ariaLabel={t("flows_diagram_minimap")}
          className="flow-map-mini"
          position="bottom-left"
          pannable
          zoomable
          nodeColor="var(--color-text-accent)"
          bgColor="var(--color-background-surface)"
          maskColor="color-mix(in srgb, var(--color-background-muted) 65%, transparent)"
          maskStrokeColor="var(--color-text-secondary)"
          onNodeClick={(_, node) => show(node.id)}
        />
      )}
    </ReactFlow>
  );
}
