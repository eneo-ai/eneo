import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { Check, Workflow } from "lucide-react";
import type { Ref } from "react";
import { useTranslations } from "use-intl";
import type { FlowDiagram } from "./flow-diagram";

type Props = {
  diagram: FlowDiagram;
  ref: Ref<HTMLButtonElement>;
  labels: ReadonlyMap<string, string>;
  names?: Map<string, string>;
  selected: string | null;
  show: (id: string) => void;
  overview?: () => void;
};

// A reading order is not a chain of dependencies. Describe the real inputs
// of each step, including those outside the current picture.
export function DiagramNavigation({
  diagram,
  names,
  selected,
  show,
  overview,
  ref,
  labels
}: Props) {
  const t = useTranslations();
  const titles = new Map<string, string>();
  const seen = new Set<string>();
  const repeated = new Set<string>();
  for (const { id, lines } of diagram.nodes) {
    const title = (names ? names.get(id) : lines[1]) || lines[0]!;
    if (seen.has(title)) repeated.add(title);
    seen.add(title);
    titles.set(id, title);
  }
  function titleOf(id: string) {
    const title = titles.get(id)!;
    return repeated.has(title) ? labels.get(id)! : title;
  }
  const inputs = new Map<string, string[]>();
  for (const { source, target, label } of diagram.edges) {
    const list = inputs.get(target) ?? [];
    const name = titleOf(source);
    list.push(label ? `${name} (${label})` : name);
    inputs.set(target, list);
  }
  function entry({ id, details }: FlowDiagram["nodes"][number]) {
    const from = inputs.get(id) ?? [];
    const summary =
      from.length > 2
        ? t("flows_diagram_other_sources", { source: from[0]!, count: from.length - 1 })
        : from.length
          ? t("flows_sketch_from", { sources: from.join(", ") })
          : undefined;
    const description = [summary, details?.review].filter(Boolean).join(" · ");
    return {
      id,
      label: <span className="wrap-anywhere whitespace-normal">{titleOf(id)}</span>,
      description: description ? (
        <span className="wrap-anywhere whitespace-normal">{description}</span>
      ) : undefined,
      endContent:
        selected === id ? <Check aria-label={t("flows_diagram_selected")} size={18} /> : undefined,
      onClick: () => show(id)
    };
  }
  const sources = diagram.nodes.filter((node) => node.kind !== "step");
  return (
    <DropdownMenu
      button={{ ref, label: t("flows_diagram_all_steps"), size: "sm" }}
      presentation="adaptive"
      menuWidth={352}
      items={[
        ...(overview
          ? [
              {
                label: t("flows_diagram_show_all"),
                icon: <Workflow aria-hidden />,
                onClick: overview
              }
            ]
          : []),
        {
          type: "section",
          title: t("flows_steps_heading"),
          items: diagram.nodes.filter((node) => node.kind === "step").map(entry)
        },
        ...(sources.length
          ? [
              {
                type: "section" as const,
                title: t("flows_diagram_other_nodes"),
                items: sources.map(entry)
              }
            ]
          : [])
      ]}
    />
  );
}
