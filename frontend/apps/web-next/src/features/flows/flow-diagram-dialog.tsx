import { useAnnounce } from "@astryxdesign/core/hooks";
import { Button } from "@astryxdesign/core/Button";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Layout, LayoutContent } from "@astryxdesign/core/Layout";
import { Text } from "@astryxdesign/core/Text";
import { Workflow } from "lucide-react";
import { lazy, Suspense, useEffect, useState } from "react";
import { useTranslations } from "use-intl";
import type { FlowDiagram } from "./flow-diagram";

function DiagramNotice({ message }: { message: string }) {
  const announce = useAnnounce();
  useEffect(() => {
    announce(message);
  }, [announce, message]);
  return <Text as="p">{message}</Text>;
}

function DiagramError() {
  const t = useTranslations();
  return <DiagramNotice message={t("flows_diagram_error")} />;
}

// No layout, canvas or image code while reading a conversation or the step list.
const DiagramView = lazy(() =>
  import("./flow-diagram-view").catch(() => ({ default: DiagramError }))
);

type Props =
  | { sketch: FlowDiagram }
  | {
      read: () => FlowDiagram | null;
      names: () => Map<string, string>;
      loading: boolean;
      refreshing?: boolean;
      failed: boolean;
    };

export function FlowDiagramButton(props: Props) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const proposal = "sketch" in props;
  const label = proposal ? t("flows_sketch_open") : t("flows_diagram_show");
  const loading = !proposal && props.loading;
  const failed = !proposal && props.failed;
  const diagram = open && !loading && !failed ? (proposal ? props.sketch : props.read()) : null;
  const pending = <DiagramNotice message={t("flows_diagram_loading")} />;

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
      <Dialog isOpen={open} onOpenChange={setOpen} variant="fullscreen">
        <Layout
          header={<DialogHeader title={diagram?.title ?? label} onOpenChange={setOpen} />}
          content={
            open ? (
              <LayoutContent>
                {failed ? (
                  <DiagramError />
                ) : loading ? (
                  pending
                ) : diagram ? (
                  <Suspense fallback={pending}>
                    <DiagramView
                      key={JSON.stringify(diagram)}
                      diagram={diagram}
                      refreshing={!proposal && props.refreshing}
                      names={proposal ? undefined : props.names()}
                    />
                  </Suspense>
                ) : (
                  <DiagramNotice message={t("flows_diagram_unavailable")} />
                )}
              </LayoutContent>
            ) : null
          }
        />
      </Dialog>
    </>
  );
}

export function SketchOutline({ diagram }: { diagram: FlowDiagram }) {
  const t = useTranslations();
  return (
    <div className="flex flex-col items-start gap-2">
      <Text weight="semibold">{diagram.title}</Text>
      <ol className="list-decimal space-y-2 ps-5 text-sm">
        {diagram.nodes
          .filter((node) => node.kind === "step")
          .map((node) => {
            const sources = diagram.edges
              .filter((edge) => edge.target === node.id)
              .map((edge) => diagram.nodes.find((n) => n.id === edge.source)!.lines[0])
              .join(", ");
            return (
              <li key={node.id} className="break-words">
                {node.lines[1]}
                <Text type="supporting" display="block" size="sm">
                  {t("flows_sketch_from", { sources })}
                </Text>
              </li>
            );
          })}
      </ol>
      <FlowDiagramButton sketch={diagram} />
    </div>
  );
}
