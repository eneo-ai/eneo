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
import { Inbox, PackageCheck } from "lucide-react";
import { memo, useEffect, useEffectEvent, useMemo, useRef, useState, type RefObject } from "react";
import { useTranslations } from "use-intl";
import type { FlowDiagram } from "./flow-diagram";
import type { diagramTrace, diagramLayout } from "./flow-diagram-layout";
import "@xyflow/react/dist/base.css";
import "./flow-diagram.css";

type Geometry = ReturnType<typeof diagramLayout>;
type Playback = ReturnType<typeof diagramTrace>;
type Item = FlowDiagram["nodes"][number];
type Box = Node<
  { item: Item; name?: string; active: boolean; detailed: boolean; vertical: boolean },
  "box"
>;
type Line = Edge<{ line: Geometry["edges"][number]; active: boolean }, "line">;
export type DiagramCamera = ReactFlowInstance<Box, Line>;

const StepBox = memo(function StepBox({ data }: NodeProps<Box>) {
  const { item, name, active, detailed, vertical } = data;
  const { details, kind, lines } = item;
  const format = [details?.input, details?.output].filter(Boolean).join(" → ");
  const title = name || (details ? details.operation : lines[1]) || lines[0];
  return (
    <div className="flow-map-box" data-kind={kind} data-active={active}>
      <Handle
        type="target"
        position={vertical ? Position.Top : Position.Left}
        isConnectable={false}
      />
      {kind === "step" ? (
        <>
          <span className="flow-map-number">{item.order}</span>
          <div className="min-w-0">
            <strong className="line-clamp-2 break-words">{title}</strong>
            {detailed && format && <span className="flow-map-format">{format}</span>}
          </div>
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
export const fit = { padding: { x: "14px", top: "16px", bottom: "52px" }, maxZoom: 1.15 } as const;
// A phone can report its new orientation before the dialog has its new
// width. Use React Flow's measured width, never the moving pan/zoom state.
function RefitOnResize({ start }: { start?: string }) {
  const width = useViewportStore((state) => state.width);
  const previous = useRef(width);
  const camera = useReactFlow<Box, Line>();
  const refit = useEffectEvent(() => {
    void camera.fitView(start ? { ...fit, nodes: [{ id: start }] } : fit);
  });
  useEffect(() => {
    if (previous.current && width && previous.current !== width) refit();
    previous.current = width;
  }, [width]);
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
  show,
  clear,
  wide,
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
  show: (id: string) => void;
  clear: () => void;
  wide: boolean;
  start?: string;
}) {
  const t = useTranslations();
  const byId = useMemo(() => new Map(diagram.nodes.map((n) => [n.id, n])), [diagram]);
  const nodes = useMemo<Box[]>(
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
          active: selected === box.id,
          detailed,
          vertical: geometry.direction === "TB"
        }
      })),
    [geometry, byId, names, selected, detailed]
  );
  const edges = useMemo<Line[]>(
    () =>
      geometry.edges.map((line) => {
        const active = line.source === selected || line.target === selected;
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
          markerEnd: active ? currentMarker : marker,
          data: { line, active }
        };
      }),
    [geometry, selected, byId, t]
  );
  // Selection uses the camera. Do not overwrite its pending fit on re-render.
  const [initialFit] = useState(() => (start ? { ...fit, nodes: [{ id: start }] } : fit));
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
        cameraRef.current = instance;
      }}
      onNodeClick={(_, node) => show(node.id)}
      onPaneClick={clear}
      aria-label={diagram.title}
    >
      <RefitOnResize start={start} />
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
