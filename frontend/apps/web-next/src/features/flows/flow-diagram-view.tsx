import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { IconButton } from "@astryxdesign/core/IconButton";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Text } from "@astryxdesign/core/Text";
import { useAnnounce, useMediaQuery } from "@astryxdesign/core/hooks";
import {
  ArrowDownFromLine,
  ArrowRightFromLine,
  Focus,
  Play,
  Square,
  ZoomIn,
  ZoomOut
} from "lucide-react";
import { type CSSProperties, useCallback, useMemo, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { PAGE_COLUMN } from "@/components/composites/page-frame";
import { useFocusRescue } from "@/lib/focus-rescue";
import { cn } from "@/lib/utils";
import { DiagramNavigation } from "./flow-diagram-navigation";
import { DiagramDownload } from "./flow-diagram-download";
import { MEDIA } from "@/lib/breakpoints";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { diagramFits, type FlowDiagram } from "./flow-diagram";
import {
  DiagramCanvas,
  frameDiagram,
  useDiagramFit,
  type DiagramCamera,
  type DiagramFrame
} from "./flow-diagram-canvas";
import { diagramFocus, diagramLayout, diagramTrace } from "./flow-diagram-layout";
import { diagramNeighborhood, neighborhoodLine } from "./flow-diagram-scope";
import { phoneStepLayout } from "./flow-diagram-phone";

type Props = { diagram: FlowDiagram; names?: Map<string, string>; refreshing?: boolean };

export default function DiagramView({ diagram: initial, names, refreshing }: Props) {
  const t = useTranslations();
  const announce = useAnnounce();
  const wide = useMediaQuery(MEDIA.lg);
  const fit = useDiagramFit();
  const phone = usePhoneScreen();
  const touch = useMediaQuery("(pointer: coarse)");
  const landscape = useMediaQuery("(orientation: landscape)");
  const smallPhone = useMediaQuery("(width < 23rem)");
  const narrow = useMediaQuery(`not all and ${MEDIA.sm}`);
  const compact = narrow || (phone && !landscape);
  const reduced = useMediaQuery("(prefers-reduced-motion: reduce)");
  const duration = reduced ? 0 : 240;
  const camera = useRef<DiagramCamera | null>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const stepMenu = useRef<HTMLButtonElement>(null);
  const overviewButton = useRef<HTMLButtonElement | null>(null);
  const rescue = useFocusRescue();
  // The adaptive menu can replace its trigger in the same render.
  const setOverviewButton = useCallback(
    (button: HTMLButtonElement | null) => {
      if (!button && overviewButton.current === document.activeElement) {
        rescue(() => stepMenu.current);
      }
      overviewButton.current = button;
    },
    [rescue]
  );
  const frameRef = useRef<DiagramFrame>(undefined);
  const zoom = (action: "zoomOut" | "zoomIn") => {
    frameRef.current = "manual";
    void camera.current?.[action]({ duration: 0 });
  };
  // The dialog keys this instance by content. Never re-layout for unrelated chat updates.
  const [diagram] = useState(initial);
  const [detailed, setDetailed] = useState(false);
  const [playing, setPlaying] = useState(false);
  if (reduced && playing) setPlaying(false);
  const [orientation, setOrientation] = useState<"LR" | "TB" | null>(null);
  const partial = useMemo(() => !diagramFits(diagram), [diagram]);
  const long = !partial && (diagram.nodes.length > 8 || diagram.edges.length > 10);
  const [overview, setOverview] = useState(false);
  const direction = orientation ?? (wide || landscape ? "LR" : "TB");
  const byId = useMemo(() => new Map(diagram.nodes.map((node) => [node.id, node])), [diagram]);
  const first = diagram.nodes.find((n) => n.kind === "step")!;
  const [selected, setSelected] = useState<string | null>(compact || long ? first.id : null);
  const focus = selected ?? (partial || detailed || (long && !overview) ? first.id : null);
  // Rotating a phone remounts the canvas. Keep the chosen step readable
  // in landscape too, but let a fresh landscape session show the overview.
  const around = partial || (long && !overview) ? focus : null;
  const start =
    !around && !overview && (compact || phone)
      ? (focus ?? (compact ? first.id : undefined))
      : undefined;
  const visible = useMemo(
    () => (around ? diagramNeighborhood(diagram, around, partial ? undefined : 6) : diagram),
    [diagram, around, partial]
  );
  const stacked = !wide && direction === "TB" && !!around;
  const detailedRows = stacked && detailed;
  const geometry = useMemo(() => {
    if (stacked && around) return phoneStepLayout(visible, around, smallPhone, detailedRows);
    const scope = around ? "step" : overview ? "overview" : "standard";
    return diagramLayout(visible, direction, scope);
  }, [visible, direction, stacked, around, overview, smallPhone, detailedRows]);
  const fitTo = (frame?: { id: string }[], ms = duration) => {
    // Keep the intended step, even while all its neighbours fit on screen.
    frameRef.current = frame;
    const area = viewport.current;
    const nodes = compact
      ? frame
      : diagramFocus(frame, geometry, area?.clientWidth ?? 0, area?.clientHeight ?? 0);
    if (camera.current && area)
      frameDiagram(camera.current, geometry, nodes, fit, area.clientWidth, area.clientHeight, ms);
  };
  const tracing = overview ? null : focus;
  const trace = useMemo(() => diagramTrace(geometry, tracing), [geometry, tracing]);
  const node = focus ? byId.get(focus) : null;
  const labels = useMemo(
    () =>
      new Map(
        diagram.nodes.map(({ id, lines }) => {
          const name = names ? names.get(id) : lines[1];
          return [id, name ? lines[0] + " · " + name : lines[0]!];
        })
      ),
    [diagram, names]
  );
  const label = (id: string) => labels.get(id)!;
  const links = (id: string) => {
    const connection = (id: string, via?: string) => ({
      id,
      text: via ? label(id) + " (" + via + ")" : label(id)
    });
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
    setPlaying(false);
    // Both views require a selection. Fitting the camera must not switch steps.
    if (partial || long || detailed) return;
    if (frameRef.current !== "manual") frameRef.current = undefined;
    setSelected(null);
    announce(diagram.description);
  };
  // A connection can lead outside the current viewport or even its neighbourhood.
  // Return keyboard focus to the new details only when leaving the old list.
  const focusDetails = useRef(false);
  const show = (id: string) => {
    const info = links(id);
    setSelected(id);
    setOverview(false);
    setPlaying(false);
    announce(
      info.targets.length + info.sources.length > 6
        ? t("flows_diagram_link_count", {
            name: label(id),
            inputs: info.sources.length,
            outputs: info.targets.length
          })
        : [
            label(id),
            info.sources.length
              ? t("flows_sketch_from", {
                  sources: info.sources.map((item) => item.text).join(", ")
                })
              : "",
            info.targets.length
              ? t("flows_diagram_to", { targets: info.targets.map((item) => item.text).join(", ") })
              : ""
          ]
            .filter(Boolean)
            .join(". ")
    );
    if (!partial && !long) fitTo([{ id }]);
    else if (around === id) fitTo();
  };
  const rotate = direction === "LR" ? t("flows_diagram_down") : t("flows_diagram_right");
  const connectionCount = sources.length + targets.length;
  const canPlay = !reduced && trace.paths.length > 0;
  const playLabel = playing ? t("flows_diagram_stop") : t("flows_diagram_play");
  const play = () => {
    if (!playing) {
      // After panning, frame the path immediately so the first pulse
      // is visible instead of playing during the camera movement.
      fitTo(around ? undefined : trace.nodes, 0);
      announce(t(tracing ? "flows_diagram_trace_hint" : "flows_diagram_play_hint"));
    }
    setPlaying(!playing);
  };
  const playIcon = playing ? <Square aria-hidden /> : <Play aria-hidden />;
  const playback = canPlay && (
    <Button
      size="sm"
      className="min-w-20"
      label={playLabel}
      icon={phone ? undefined : playIcon}
      onClick={play}
    />
  );
  const toggleOverview = () => {
    setPlaying(false);
    if (compact && overview) stepMenu.current?.focus();
    announce(overview && focus ? label(focus) : t("flows_diagram_overview"));
    setOverview(!overview);
  };
  const reset = around ? t("flows_diagram_recenter") : t("flows_diagram_fit");
  const more = node?.details;
  const fields = [
    [t("flows_diagram_in"), more?.input],
    [t("flows_diagram_does"), more?.operation],
    [t("flows_diagram_out"), more?.output],
    [t("flows_diagram_review"), more?.review],
    [t("mcp_section_connection"), more?.external],
    [t("flows_diagram_resources"), more?.resources?.join(", ")]
  ] as const;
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
      : diagram;
  return (
    <div
      className="flow-map flex h-full min-h-96 flex-col gap-3"
      data-tracing={playing && canPlay && !!tracing}
      style={
        playing
          ? ({
              "--flow-hop": trace.duration + "ms",
              "--flow-out": trace.end - trace.duration + "ms"
            } as CSSProperties)
          : undefined
      }
    >
      <div className={cn(PAGE_COLUMN, "flex flex-wrap items-center justify-between gap-2")}>
        <SegmentedControl
          label={t("flows_diagram_mode")}
          value={detailed ? "details" : "simple"}
          onChange={(value) => {
            setPlaying(false);
            setDetailed(value === "details");
          }}
          size="sm"
        >
          <SegmentedControlItem value="simple" label={t("flows_diagram_simple")} />
          <SegmentedControlItem value="details" label={t("flows_diagram_details")} />
        </SegmentedControl>
        {long || partial ? (
          <DiagramNavigation
            ref={stepMenu}
            diagram={diagram}
            labels={labels}
            names={names}
            selected={focus}
            show={show}
            overview={compact && long && !overview ? toggleOverview : undefined}
          />
        ) : (
          <DropdownMenu
            button={{ label: t("flows_diagram_focus"), size: "sm" }}
            presentation="adaptive"
            items={diagram.nodes.map((n) => ({ label: label(n.id), onClick: () => show(n.id) }))}
          />
        )}
        <div className="phone:grow phone:justify-between flex flex-wrap items-center gap-1 md:grow-0">
          {playback}
          <IconButton
            label={rotate}
            tooltip={touch ? undefined : rotate}
            icon={
              direction === "LR" ? (
                <ArrowDownFromLine aria-hidden />
              ) : (
                <ArrowRightFromLine aria-hidden />
              )
            }
            variant="ghost"
            onClick={() => {
              setPlaying(false);
              setOrientation(direction === "LR" ? "TB" : "LR");
            }}
          />
          <IconButton
            label={t("flows_diagram_zoom_out")}
            tooltip={touch ? undefined : t("flows_diagram_zoom_out")}
            icon={<ZoomOut aria-hidden />}
            variant="ghost"
            onClick={() => zoom("zoomOut")}
          />
          <IconButton
            label={t("flows_diagram_zoom_in")}
            tooltip={touch ? undefined : t("flows_diagram_zoom_in")}
            icon={<ZoomIn aria-hidden />}
            variant="ghost"
            onClick={() => zoom("zoomIn")}
          />
          <IconButton
            label={reset}
            tooltip={touch ? undefined : reset}
            icon={<Focus aria-hidden />}
            variant="ghost"
            onClick={() => {
              clear();
              fitTo();
            }}
          />
        </div>
      </div>
      {long && (
        <div className={cn(PAGE_COLUMN, "flex items-center justify-between gap-2")}>
          <Text weight="semibold" className="min-w-0 wrap-anywhere">
            {around ? label(around) : t("flows_diagram_overview")}
            {overview && compact && (
              <span className="text-ax-text-secondary block text-sm font-normal">
                {t("flows_diagram_zoom_hint")}
              </span>
            )}
            {around && visible.edges.length < connectionCount && (
              <span className="text-ax-text-secondary block font-normal">
                {t("flows_diagram_scope", { shown: visible.edges.length, total: connectionCount })}
              </span>
            )}
          </Text>
          {(!compact || overview) && (
            <Button
              ref={setOverviewButton}
              size="sm"
              className="shrink-0"
              label={around ? t("flows_diagram_show_all") : t("flows_diagram_connections")}
              onClick={toggleOverview}
            />
          )}
        </div>
      )}
      {partial && node && (
        <Text weight="semibold" size="sm" display="block" className={PAGE_COLUMN}>
          {summary}
        </Text>
      )}
      {compact &&
        !around &&
        !long &&
        node &&
        connectionCount > 0 &&
        names &&
        connectionCount <= 4 && (
          <div className="text-center text-sm font-semibold tabular-nums" aria-hidden="true">
            {neighborhoodLine(visible, node.id)}
          </div>
        )}
      <div
        ref={viewport}
        style={
          stacked
            ? { minHeight: geometry.height + 38 }
            : overview && compact
              ? { minHeight: "55dvh" }
              : undefined
        }
        className="rounded-ax-container border-ax-border relative min-h-56 flex-1 overflow-hidden border"
      >
        <DiagramCanvas
          key={direction + (compact ? "-compact" : "") + (around ?? "")}
          diagram={diagram}
          stacked={stacked}
          overview={long && overview}
          geometry={geometry}
          labels={labels}
          names={names}
          selected={focus}
          detailed={detailed}
          trace={playing && canPlay ? trace : null}
          setPlaying={setPlaying}
          reduced={reduced}
          camera={camera}
          frameRef={frameRef}
          show={show}
          clear={clear}
          compact={compact}
          wide={wide}
          fit={fit}
          start={start}
        />
      </div>
      <div
        key={focus}
        ref={(region) => {
          if (region && focusDetails.current) {
            focusDetails.current = false;
            region.focus();
          }
        }}
        role="region"
        aria-label={node ? t("flows_diagram_selected") : t("flows_diagram_overview")}
        tabIndex={0}
        className={cn(
          PAGE_COLUMN,
          "focus-visible:outline-ring rounded-ax-inner max-h-[clamp(11rem,26dvh,15rem)] shrink-0 overflow-auto text-sm break-words focus-visible:outline-2 focus-visible:outline-offset-2 md:max-h-[clamp(9rem,20dvh,13rem)] min-[144rem]:max-h-[min(20dvh,24rem)]"
        )}
      >
        {node ? (
          <div className="grid grid-cols-2 gap-x-3 gap-y-2 md:grid-cols-3 md:gap-x-6">
            <div className="col-span-2 md:col-span-1">
              <Text weight="semibold" display="block">
                {label(node.id)}
              </Text>
              {node.explanation && <p>{node.explanation}</p>}
              {!names && more?.review && (
                <p className="text-ax-text-secondary mt-1">{more.review}</p>
              )}
              {names && more ? (
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
                  {fields.map(
                    ([title, value]) =>
                      value && (
                        <div key={title} className="contents">
                          <dt className="text-ax-text-secondary">{title}</dt>
                          <dd>{value}</dd>
                        </div>
                      )
                  )}
                </dl>
              ) : null}
              {more?.resources && (
                <Text type="supporting" display="block" size="sm">
                  {t("flows_diagram_resources_hint")}
                </Text>
              )}
              {!names && detailed && (
                <Text type="supporting" display="block" size="sm">
                  {t("flows_diagram_proposal_formats")}
                </Text>
              )}
              {!names && !targets.length && (
                <Text display="block" size="sm">
                  {t("flows_diagram_proposal_end")}
                </Text>
              )}
            </div>
            {(
              [
                [t("flows_diagram_sources"), sources],
                [t("flows_diagram_targets"), targets]
              ] as const
            ).map(
              ([heading, values]) =>
                values.length > 0 && (
                  <div
                    key={heading}
                    className={!sources.length || !targets.length ? "col-span-2" : undefined}
                  >
                    <Text weight="semibold" display="block">
                      {heading} ({values.length})
                    </Text>
                    <ul>
                      {values.map(({ id, text }) => (
                        <li key={id}>
                          {/* The whole name must wrap on a phone. An ellipsis can hide the difference between two steps. */}
                          <button
                            type="button"
                            className="text-ax-text-accent hover:bg-ax-hover focus-visible:outline-ring rounded-ax-inner min-h-6 max-w-full cursor-pointer text-start wrap-anywhere underline underline-offset-2 focus-visible:outline-2 focus-visible:-outline-offset-2 pointer-coarse:min-h-11"
                            onClick={() => {
                              focusDetails.current = true;
                              show(id);
                            }}
                          >
                            {text}
                          </button>
                        </li>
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
      <DiagramDownload
        diagram={diagram}
        image={image}
        direction={geometry.direction}
        proposal={!names}
        refreshing={refreshing}
      />
    </div>
  );
}
