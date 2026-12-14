import { useAnnounce } from "@astryxdesign/core/hooks";
import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { VStack } from "@astryxdesign/core/VStack";
import { Layout, LayoutContent } from "@astryxdesign/core/Layout";
import { Text } from "@astryxdesign/core/Text";
import { UserRoundCheck, Workflow } from "lucide-react";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "use-intl";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { blockingError, ListError } from "@/components/composites/query-state";
import { getFlow } from "./editor/editor-api";
import { storeFlow } from "./flows-api";
import { handleChunkFailure } from "@/lib/chunk-recovery";
import { useOnline } from "@/lib/hooks/use-online";
import type { FlowDiagram } from "./flow-diagram";
import { useFocusHandoff } from "./use-focus-handoff";
// Load styles with the launcher. Vite can skip a failed CSS preload on retry.
import "@xyflow/react/dist/base.css";
import "./flow-diagram.css";

function DiagramNotice({ message }: { message: string }) {
  const announce = useAnnounce();
  useEffect(() => {
    announce(message);
  }, [announce, message]);
  return <Text as="p">{message}</Text>;
}

type DiagramProps = React.ComponentProps<typeof import("./flow-diagram-view").default>;
type RetryProps = { onRetry: () => void; retried: boolean };

function DiagramLoadError({ onRetry, retried }: RetryProps) {
  const t = useTranslations();
  const online = useOnline();
  return (
    <div className="flex flex-col items-start gap-3">
      <DiagramNotice message={t(online ? "flows_diagram_load_failed" : "offline_banner_title")} />
      <div className="flex flex-wrap gap-2">
        <Button label={t("retry")} isDisabled={!online} onClick={onRetry} />
        {retried && (
          <Button
            variant="ghost"
            label={t("session_reload")}
            isDisabled={!online}
            onClick={() => window.location.reload()}
          />
        )}
      </div>
    </div>
  );
}

// React caches a rejected import on the lazy component. Give each attempt
// its own instance, mounted only while a diagram is open.
const lazyDiagramView = () =>
  lazy<React.ComponentType<DiagramProps & RetryProps>>(() =>
    import("./flow-diagram-view").catch((error: unknown) => {
      handleChunkFailure(error);
      return { default: DiagramLoadError };
    })
  );

function DeferredDiagram({
  returnFocus,
  viewKey,
  ...props
}: DiagramProps & { returnFocus: () => void; viewKey: string }) {
  const t = useTranslations();
  const [{ View, retried }, setAttempt] = useState(() => ({
    View: lazyDiagramView(),
    retried: false
  }));
  return (
    <Suspense fallback={<DiagramNotice message={t("flows_diagram_loading")} />}>
      <View
        key={viewKey}
        {...props}
        retried={retried}
        onRetry={() => {
          returnFocus();
          setAttempt({ View: lazyDiagramView(), retried: true });
        }}
      />
    </Suspense>
  );
}

type SavedRevision = { flowId: string; revision: number };

// An assistant read stamped R can contain a newer prompt. A separate read
// after those prompts cannot join an earlier page refresh or fall back to
// its cached revision on cancellation. Only saved, redacted diagrams get a key.
function useDiagramCheck(key: string | null, saved?: SavedRevision) {
  const client = useQueryClient();
  const { flowId, revision } = saved ?? {};
  const check = useQuery({
    queryKey: ["flows", "diagram", flowId, revision, saved ? key : null],
    enabled: !!flowId && !!key,
    queryFn: ({ signal }) => getFlow(flowId!, signal),
    staleTime: Infinity,
    gcTime: 0,
    retry: false
  });
  const flow = check.data;
  useEffect(() => {
    if (flow && revision !== undefined && flow.draft_revision > revision) storeFlow(client, flow);
  }, [client, flow, revision]);
  return check;
}

type Props =
  | { sketch: FlowDiagram }
  | {
      read: () => FlowDiagram | null;
      names: () => Map<string, string>;
      loading: boolean;
      refreshing?: boolean;
      verify?: SavedRevision;
      failure?: React.ReactElement | null;
    };

export function FlowDiagramButton(props: Props) {
  const t = useTranslations();
  // Mount on first use, then let Astryx close the dialog and restore focus.
  const [open, setOpen] = useState<boolean>();
  const proposal = "sketch" in props;
  const label = proposal ? t("flows_sketch_open") : t("flows_diagram_show");
  const loading = !proposal && props.loading;
  const failure = !proposal && props.failure;
  const ready = open && !loading && !failure;
  const candidate = ready ? (proposal ? props.sketch : props.read()) : null;
  // A reorder can also make a newer prompt invalid against the old step order.
  const key = ready ? JSON.stringify(candidate) : null;
  const saved = !proposal && ready ? props.verify : undefined;
  const check = useDiagramCheck(key, saved);
  const revision = check.data?.draft_revision;
  const failed =
    saved && (blockingError(check) || (revision !== undefined && revision < saved.revision));
  const verified = !saved || revision === saved.revision;
  const diagram = verified ? candidate : null;
  const viewKey = failure || failed ? "read-error" : verified && key ? key : "loading";
  const layout = useRef<HTMLDivElement>(null);
  // A new revision may renumber steps. Return to the focusable DialogHeader
  // title instead of treating the old step number as the same selection.
  const heading = () => layout.current?.querySelector("h2");
  const handoff = useFocusHandoff(open ? viewKey : false, heading);

  function renderView() {
    if (failure) return failure;
    if (failed)
      return (
        <ListError
          title={t("flow_step_editor_reload_failed")}
          error={check.error}
          isRetrying={check.isFetching}
          onRetry={() => void check.refetch({ cancelRefetch: false })}
        />
      );
    if (loading || !verified) return <DiagramNotice message={t("flows_diagram_loading")} />;
    if (!diagram) return <DiagramNotice message={t("flows_diagram_unavailable")} />;
    return (
      <DeferredDiagram
        viewKey={viewKey}
        diagram={diagram}
        refreshing={!proposal && props.refreshing}
        names={proposal ? undefined : props.names()}
        returnFocus={() => heading()?.focus()}
      />
    );
  }

  return (
    <>
      <Button
        label={label}
        size="sm"
        icon={<Workflow aria-hidden="true" />}
        variant={proposal ? "secondary" : "ghost"}
        aria-haspopup="dialog"
        onClick={(event) => {
          // Touch WebKit does not focus a tapped button. Give the dialog a return target.
          event.currentTarget.focus({ preventScroll: true });
          setOpen(true);
        }}
      />
      {/* Keep graph and live-region updates outside the shell. Its :has()
          rules otherwise restyle the whole step list behind the dialog. */}
      {open !== undefined &&
        createPortal(
          <Dialog isOpen={open} onOpenChange={setOpen} variant="fullscreen">
            <Layout
              ref={layout}
              header={<DialogHeader title={diagram?.title ?? label} onOpenChange={setOpen} />}
              content={
                open ? (
                  <LayoutContent>
                    <div className="contents" {...handoff}>
                      {renderView()}
                    </div>
                  </LayoutContent>
                ) : null
              }
            />
          </Dialog>,
          document.body
        )}
    </>
  );
}

export function SketchOutline({
  diagram,
  ask
}: {
  diagram: FlowDiagram;
  ask?: (question: string) => void;
}) {
  const t = useTranslations();
  const labels = new Map(
    diagram.nodes.map((node) => [
      node.id,
      node.kind === "source" ? t("flows_sketch_material_source") : node.lines[0]
    ])
  );
  const steps = diagram.nodes
    .filter((node) => node.kind === "step")
    .map((node) => ({
      node,
      sources: diagram.edges
        .filter((edge) => edge.target === node.id)
        .map((edge) => labels.get(edge.source))
        .join(", ")
    }));
  return (
    <VStack gap={3} className="min-w-0">
      <Text weight="semibold">{diagram.title}</Text>
      <ol className="m-0 list-decimal space-y-4 ps-5 text-sm marker:font-semibold">
        {steps.map(({ node, sources }) => (
          <li key={node.id} className="ps-1 wrap-anywhere">
            <Text weight="semibold">{node.lines[1]}</Text>
            <VStack gap={1} className="mt-1">
              {node.explanation && <Text>{node.explanation}</Text>}
              <Text type="supporting" size="sm">
                {t("flows_sketch_from", { sources })}
              </Text>
              {node.details?.review && (
                <div className="flex items-start gap-1.5">
                  <UserRoundCheck aria-hidden className="mt-0.5 size-4 shrink-0" />
                  <Text weight="medium">{node.details.review}</Text>
                </div>
              )}
            </VStack>
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap gap-2">
        <FlowDiagramButton sketch={diagram} />
        {ask && (
          <DropdownMenu
            presentation="adaptive"
            button={{ label: t("flows_diagram_ask_step"), size: "sm" }}
            items={steps.map(({ node, sources }) => ({
              label: node.lines.join(" · "),
              onClick: (event) => {
                const question = t("flows_diagram_ask_question", {
                  order: node.order!,
                  name: node.lines[1]!,
                  sources
                });
                // Astryx presents the menu as a modal sheet on touch screens.
                // The composer is inert until the sheet releases focus.
                const sheet = event.currentTarget.closest("dialog[open]");
                if (sheet) sheet.addEventListener("close", () => ask(question), { once: true });
                else ask(question);
              }
            }))}
          />
        )}
      </div>
    </VStack>
  );
}
