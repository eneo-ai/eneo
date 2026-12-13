import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { Text } from "@astryxdesign/core/Text";
import { Braces, Download, FileImage, Printer } from "lucide-react";
import { useState } from "react";
import { useTranslations } from "use-intl";
import { PAGE_COLUMN } from "@/components/composites/page-frame";
import { cn } from "@/lib/utils";
import { saveBlob } from "@/features/files/signed-file-url";
import { toast } from "@/lib/toast";
import type { FlowDiagram } from "./flow-diagram";
import { diagramJson, diagramPicture, withoutSketchNames } from "./flow-diagram-export";
import { diagramLayout, diagramSvg } from "./flow-diagram-layout";
import { printDiagram } from "./flow-diagram-print";

type Props = {
  diagram: FlowDiagram;
  image: FlowDiagram;
  geometry: ReturnType<typeof diagramLayout>;
  proposal: boolean;
  refreshing?: boolean;
};

export function DiagramDownload({ diagram, image, geometry, proposal, refreshing }: Props) {
  const t = useTranslations();
  const [includeNames, setIncludeNames] = useState(false);
  const excerpt = diagram !== image;
  const download = (format: "svg" | "print" | "json") => {
    if (refreshing) return;
    const redact = proposal && !includeNames;
    const forExport = (source: FlowDiagram) =>
      redact
        ? {
            ...withoutSketchNames(source),
            description: source.description + " " + t("flows_diagram_names_omitted")
          }
        : source;
    const model = forExport(diagram);
    const base = proposal ? "flow-sketch" : "flow-diagram";
    // Consent to share suggested names applies to this file only.
    setIncludeNames(false);
    if (format === "json") {
      const json = diagramJson(model, proposal ? "proposal" : "configured");
      saveBlob(new Blob([json], { type: "application/json" }), base + "-description.json");
      return;
    }
    const picture = proposal
      ? excerpt
        ? forExport(image)
        : model
      : diagramPicture(image, t("flows_diagram_resources"));
    const svg = diagramSvg(
      picture,
      picture === image ? geometry : diagramLayout(picture, geometry.direction)
    );
    if (format === "print") {
      if (!printDiagram(model, svg, t, excerpt ? image.description : undefined))
        toast.error(t("flows_diagram_print_blocked"));
    } else {
      saveBlob(
        new Blob([svg], { type: "image/svg+xml;charset=utf-8" }),
        base + (excerpt ? "-excerpt.svg" : ".svg")
      );
    }
  };

  return (
    <div className={cn(PAGE_COLUMN, "flex flex-wrap items-center gap-x-4 gap-y-1")}>
      <DropdownMenu
        button={{
          label: t("flows_diagram_export"),
          size: "sm",
          icon: <Download aria-hidden />,
          isDisabled: refreshing
        }}
        presentation="adaptive"
        items={[
          {
            label: t(excerpt ? "flows_diagram_download_excerpt" : "flows_diagram_download"),
            icon: <FileImage aria-hidden />,
            onClick: () => download("svg")
          },
          {
            label: t("flows_diagram_print"),
            description: t("flows_diagram_print_hint"),
            icon: <Printer aria-hidden />,
            onClick: () => download("print")
          },
          {
            label: t("flows_diagram_json"),
            description: t("flows_diagram_json_hint"),
            icon: <Braces aria-hidden />,
            onClick: () => download("json")
          }
        ]}
      />
      {proposal ? (
        <CheckboxInput
          label={t("flows_diagram_names")}
          value={includeNames}
          onChange={setIncludeNames}
        />
      ) : null}
      <Text type="supporting" size="sm" className="min-w-36 flex-1">
        {refreshing
          ? t("flows_diagram_loading")
          : proposal
            ? t(includeNames ? "flows_diagram_export_sketch" : "flows_diagram_anonymous")
            : t("flows_diagram_export_saved")}
      </Text>
    </div>
  );
}
