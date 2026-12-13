import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { IconButton } from "@astryxdesign/core/IconButton";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Text } from "@astryxdesign/core/Text";
import { useAnnounce, useMediaQuery } from "@astryxdesign/core/hooks";
import {
  ArrowDownFromLine,
  ArrowRightFromLine,
  Download,
  Focus,
  Play,
  ZoomIn,
  ZoomOut
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { saveBlob } from "@/features/files/signed-file-url";
import { diagramFits, type FlowDiagram } from "./flow-diagram";
import { DiagramCanvas, fit, type DiagramCamera } from "./flow-diagram-canvas";
import { diagramLayout, diagramSvg } from "./flow-diagram-layout";
import { diagramNeighborhood, neighborhoodLine } from "./flow-diagram-scope";

type Props = { diagram: FlowDiagram; names?: Map<string, string>; refreshing?: boolean };

export default function DiagramView({ diagram: initial, names, refreshing }: Props) {
  const t = useTranslations();
  const announce = useAnnounce();
  const wide = useMediaQuery("(min-width: 64rem)");
  const compact = useMediaQuery("(max-width: 40rem)");
  const reduced = useMediaQuery("(prefers-reduced-motion: reduce)");
  const duration = reduced ? 0 : 240;
  const camera = useRef<DiagramCamera | null>(null);
  // The dialog keys this instance by content. Never re-layout for unrelated chat updates.
  const [diagram] = useState(initial);
  const [detailed, setDetailed] = useState(false);
  const [replay, setReplay] = useState(0);
  const [orientation, setOrientation] = useState<"LR" | "TB" | null>(null);
  const [selected, setSelected] = useState<string | null>(() =>
    compact ? diagram.nodes.find((n) => n.kind === "step")!.id : null
  );
  const partial = !diagramFits(diagram);
  const long = !partial && diagram.nodes.length > 10;
  const direction = orientation ?? (wide ? "LR" : "TB");
  const byId = useMemo(() => new Map(diagram.nodes.map((node) => [node.id, node])), [diagram]);
  const first = diagram.nodes.find((n) => n.kind === "step")!;
  const focus = selected ?? (partial || detailed ? first.id : null);
  const around = partial ? focus : null;
  const visible = useMemo(
    () => (around ? diagramNeighborhood(diagram, around) : diagram),
    [diagram, around]
  );
  const geometry = useMemo(() => diagramLayout(visible, direction), [visible, direction]);
  const node = focus ? byId.get(focus) : null;
  const label = (id: string) => {
    const item = byId.get(id)!;
    const name = names ? names.get(id) : item.lines[1];
    return name ? item.lines[0] + " · " + name : item.lines[0]!;
  };
  const links = (id: string) => {
    const connection = (other: string, via?: string) =>
      via ? label(other) + " (" + via + ")" : label(other);
    return {
      sources: diagram.edges
        .filter((e) => e.target === id)
        .map((e) => connection(e.source, e.label)),
      targets: diagram.edges
        .filter((e) => e.source === id)
        .map((e) => connection(e.target, e.label))
    };
  };
  const { sources, targets } = focus ? links(focus) : { sources: [], targets: [] };
  const summary = partial
    ? t("flows_diagram_scope", {
        shown: visible.edges.length,
        total: sources.length + targets.length
      })
    : diagram.description;
  const clear = () => {
    // Both views require a selection. Fitting the camera must not switch steps.
    if (partial || detailed) return;
    setSelected(null);
    setReplay(0);
    announce(diagram.description);
  };
  const show = (id: string) => {
    const info = links(id);
    setSelected(id);
    setReplay(0);
    announce(
      info.targets.length + info.sources.length > 6
        ? t("flows_diagram_link_count", {
            name: label(id),
            inputs: info.sources.length,
            outputs: info.targets.length
          })
        : [
            label(id),
            info.sources.length ? t("flows_sketch_from", { sources: info.sources.join(", ") }) : "",
            info.targets.length ? t("flows_diagram_to", { targets: info.targets.join(", ") }) : ""
          ]
            .filter(Boolean)
            .join(". ")
    );
    if (!partial || (compact && id === focus))
      void camera.current?.fitView({ ...fit, nodes: [{ id }], duration, interpolate: "linear" });
  };
  const rotate = direction === "LR" ? t("flows_diagram_down") : t("flows_diagram_right");
  const reset = partial ? t("flows_diagram_recenter") : t("flows_diagram_fit");
  const more = node?.details;
  const fields = [
    [t("flows_diagram_in"), more?.input],
    [t("flows_diagram_does"), more?.operation],
    [t("flows_diagram_out"), more?.output],
    [t("flows_diagram_review"), more?.review]
  ] as const;
  const download = () => {
    if (refreshing) return;
    const image =
      partial && node
        ? {
            ...visible,
            title: visible.title + " · " + t("flows_diagram_excerpt"),
            description: t("flows_diagram_scope_image", {
              name: node.lines[0]!,
              shown: visible.edges.length,
              total: sources.length + targets.length
            })
          }
        : visible;
    saveBlob(
      new Blob([diagramSvg(image, geometry)], { type: "image/svg+xml;charset=utf-8" }),
      partial ? "flow-detail.svg" : names ? "flow.svg" : "flow-sketch.svg"
    );
  };

  return (
    <div className="flow-map flex h-full min-h-96 flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl
          label={t("flows_diagram_mode")}
          value={detailed ? "details" : "simple"}
          onChange={(value) => setDetailed(value === "details")}
          size="sm"
        >
          <SegmentedControlItem value="simple" label={t("flows_diagram_simple")} />
          <SegmentedControlItem value="details" label={t("flows_diagram_details")} />
        </SegmentedControl>
        <DropdownMenu
          button={{ label: t("flows_diagram_focus"), size: "sm" }}
          presentation="adaptive"
          items={diagram.nodes.map((n) => ({ label: label(n.id), onClick: () => show(n.id) }))}
        />
        <div className="flex flex-wrap items-center gap-1">
          {!reduced && (
            <Button
              size="sm"
              label={t("flows_diagram_play")}
              icon={<Play aria-hidden />}
              onClick={() => {
                void camera.current?.fitView({ ...fit, duration });
                setReplay((n) => n + 1);
                announce(t("flows_diagram_play_hint"));
              }}
            />
          )}
          <IconButton
            label={rotate}
            tooltip={rotate}
            icon={
              direction === "LR" ? (
                <ArrowDownFromLine aria-hidden />
              ) : (
                <ArrowRightFromLine aria-hidden />
              )
            }
            variant="ghost"
            onClick={() => setOrientation(direction === "LR" ? "TB" : "LR")}
          />
          <IconButton
            label={t("flows_diagram_zoom_out")}
            tooltip={t("flows_diagram_zoom_out")}
            icon={<ZoomOut aria-hidden />}
            variant="ghost"
            onClick={() => void camera.current?.zoomOut({ duration })}
          />
          <IconButton
            label={t("flows_diagram_zoom_in")}
            tooltip={t("flows_diagram_zoom_in")}
            icon={<ZoomIn aria-hidden />}
            variant="ghost"
            onClick={() => void camera.current?.zoomIn({ duration })}
          />
          <IconButton
            label={reset}
            tooltip={reset}
            icon={<Focus aria-hidden />}
            variant="ghost"
            onClick={() => {
              clear();
              void camera.current?.fitView({ ...fit, duration });
            }}
          />
        </div>
      </div>
      {partial && node && (
        <div>
          <Text weight="semibold" size="sm" display="block">
            {summary}
          </Text>
          {compact && (
            <div className="text-center text-sm font-semibold tabular-nums" aria-hidden="true">
              {neighborhoodLine(visible, node.id)}
            </div>
          )}
        </div>
      )}
      <div className="rounded-ax-container border-ax-border relative min-h-56 flex-1 overflow-hidden border">
        <DiagramCanvas
          key={direction + (around ?? "")}
          diagram={visible}
          geometry={geometry}
          names={names}
          selected={focus}
          detailed={detailed}
          replay={replay}
          camera={camera}
          show={show}
          clear={clear}
          wide={wide}
          start={long || compact ? (focus ?? first.id) : undefined}
        />
      </div>
      <div
        key={focus}
        role="region"
        aria-label={node ? t("flows_diagram_selected") : t("flows_diagram_overview")}
        tabIndex={0}
        className="focus-visible:outline-ring rounded-ax-inner max-h-36 shrink-0 overflow-auto text-sm break-words focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        {node ? (
          <div className="grid gap-x-6 gap-y-1 lg:grid-cols-3">
            <div>
              <Text weight="semibold" display="block">
                {label(node.id)}
              </Text>
              {detailed && more ? (
                <dl>
                  {fields.map(
                    ([title, value]) =>
                      value && (
                        <div key={title} className="flex flex-wrap gap-x-2">
                          <dt className="text-ax-text-secondary">{title}</dt>
                          <dd>{value}</dd>
                        </div>
                      )
                  )}
                </dl>
              ) : names ? (
                node.lines.slice(1).join(" · ")
              ) : detailed ? (
                t("flows_diagram_proposed_formats")
              ) : null}
            </div>
            {(
              [
                [t("flows_diagram_sources"), sources],
                [t("flows_diagram_targets"), targets]
              ] as const
            ).map(
              ([heading, values]) =>
                values.length > 0 && (
                  <div key={heading}>
                    <Text weight="semibold" display="block">
                      {heading} ({values.length})
                    </Text>
                    <ul>
                      {values.map((text, index) => (
                        <li key={index}>{text}</li>
                      ))}
                    </ul>
                  </div>
                )
            )}
          </div>
        ) : (
          diagram.description
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          label={partial ? t("flows_diagram_download_excerpt") : t("flows_diagram_download")}
          icon={<Download aria-hidden />}
          isDisabled={refreshing}
          onClick={download}
        />
        <Text type="supporting" size="sm" className="min-w-40 flex-1">
          {refreshing
            ? t("flows_diagram_loading")
            : names
              ? t("flows_diagram_export_saved")
              : t("flows_diagram_export_sketch")}
        </Text>
      </div>
    </div>
  );
}
