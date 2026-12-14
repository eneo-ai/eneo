import { readMeaning, readTone } from "./editor/request-preview";
import {
  readHttpConfig,
  readInputBindings,
  readTemplateFill,
  readToolConfig,
  runResultHost
} from "./editor/step-configs";
import { outputModeLabel } from "./editor/step-labels";
import {
  INPUT_SOURCES,
  INPUT_TYPES,
  OUTPUT_MODES,
  OUTPUT_TYPES,
  stepUsesModel,
  templateBindingToken
} from "./editor/step-rules";
import { formFieldsOf } from "./editor/step-variables";
import { flowDeliverables } from "./flow-deliverables";
import { producesLabel, readLabel, stepInputLabels } from "./flow-labels";
import {
  senderReadSummary,
  stepReadSummary,
  tokensOf,
  type CanRead,
  type StepPrompts
} from "./flow-steps";
import type { FlowPublic, FlowStep } from "./flows-api";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** Configured sources and files, independent of any run's retrieval results. */
export type DiagramResourceCounts = {
  collections: number;
  sites: number;
  integrations: number;
  files: number;
};

export type FlowDiagram = {
  title: string;
  description: string;
  nodes: {
    id: string;
    kind: "step" | "source" | "delivery";
    lines: string[];
    order?: number;
    explanation?: string;
    details?: {
      input?: string;
      compactInput?: string;
      output?: string;
      operation?: string;
      review?: string;
      resources?: string[];
      external?: string;
    };
  }[];
  edges: { source: string; target: string; label?: string }[];
};

const MAX_STEPS = 50;
const MAX_NODES = 80;
const MAX_EDGES = 90;
const MAX_HOPS = 400;

/** Limit layout work without cutting dependencies out of the saved model. */
export function diagramFits({ nodes, edges }: FlowDiagram): boolean {
  if (nodes.length > MAX_NODES || edges.length > MAX_EDGES) return false;
  const positions = new Map<string, number>([["material", 0]]);
  let last = 0;
  for (const node of nodes) {
    if (node.order === undefined) continue;
    positions.set(node.id, node.order);
    last = Math.max(last, node.order);
  }
  positions.set("delivery", last + 1);
  let hops = 0;
  for (const edge of edges) {
    const source = positions.get(edge.source);
    const target = positions.get(edge.target);
    // Each external HTTP or tool source sits next to its own step.
    hops += source === undefined || target === undefined ? 1 : Math.abs(target - source);
  }
  return hops <= MAX_HOPS;
}

function formatLabel(type: FlowStep["output_type"], t: Translate): string {
  return type === "docx" ? t("flows_diagram_docx") : t(`flow_add_step_io_${type}`);
}

function outputFormat(step: FlowStep, t: Translate): string | undefined {
  if (step.output_mode !== "http_post") return formatLabel(step.output_type, t);
  // Only an explicit body format tells us what the HTTP call sends.
  const { mode } = readHttpConfig(step.output_config, "output").body;
  if (mode === "run_result" || mode === "json_template") return formatLabel("json", t);
  if (mode === "text_template") return formatLabel("text", t);
  return undefined;
}

function resourceLabels(counts: DiagramResourceCounts, t: Translate): string[] {
  const entries = [
    ["flows_diagram_collections", counts.collections],
    ["flows_diagram_sites", counts.sites],
    ["flows_diagram_integrations", counts.integrations],
    ["flows_diagram_files", counts.files]
  ] as const;
  return entries.flatMap(([key, count]) =>
    Number.isSafeInteger(count) && count > 0 ? [t(key, { count })] : []
  );
}

// These are shape checks. Keep dependency resolution with the step cards.
function supported(step: FlowStep, sends: boolean): boolean {
  if (step.output_mode === "http_post" && !readHttpConfig(step.output_config, "output").url.trim())
    return false;
  if (sends) return true;
  if (step.output_mode === "template_fill")
    return !!readTemplateFill(step.output_config).templateAssetId;
  if (readInputBindings(step.input_bindings).status === "unsupported") return false;
  if (step.input_source === "http_get")
    return !!readHttpConfig(step.input_config, "input").url.trim();
  if (step.input_source !== "tool") return true;
  const tool = readToolConfig(step.input_config);
  return (
    !!tool &&
    Object.values(tool.arguments).every(
      (value) =>
        typeof value !== "string" || tokensOf(value).length === 0 || !!templateBindingToken(value)
    )
  );
}

/**
 * A diagram of the saved configuration, using the step cards' reading rules.
 * Only catalog labels and validated numbers may enter the downloadable diagram.
 * In particular, label helpers echo unknown API values, so check the enums first.
 */
export function flowDiagram(
  steps: readonly FlowStep[],
  prompts: StepPrompts,
  t: Translate,
  revision: number,
  metadataJson: FlowPublic["metadata_json"] = null,
  resourcesByAssistant?: ReadonlyMap<string, DiagramResourceCounts>
): FlowDiagram | null {
  if (
    !steps.length ||
    steps.length > MAX_STEPS ||
    !Number.isSafeInteger(revision) ||
    revision < 0
  ) {
    return null;
  }
  const ordered = [...steps].sort((a, b) => a.step_order - b.step_order);
  const flow = { steps: ordered, metadata_json: metadataJson };
  const canRead: CanRead = (token, order, place) =>
    readTone(readMeaning(token, order, flow, place)) === "reads";
  const checks = { canRead, formFields: new Set(formFieldsOf(flow).map((field) => field.name)) };
  const { sender, deliverables } = flowDeliverables(ordered);
  if (sender && (!deliverables.length || !runResultHost(sender))) return null;

  const nodes = new Map<string, FlowDiagram["nodes"][number]>();
  const edges: FlowDiagram["edges"] = [];
  for (const [index, step] of ordered.entries()) {
    const order = step.step_order;
    if (
      order !== index + 1 ||
      !INPUT_SOURCES.includes(step.input_source) ||
      !INPUT_TYPES.includes(step.input_type) ||
      !OUTPUT_TYPES.includes(step.output_type) ||
      !OUTPUT_MODES.includes(step.output_mode) ||
      (step.output_mode === "http_post" && order !== steps.length)
    ) {
      return null;
    }

    // A deterministic step may share an assistant without reading its prompt.
    const usesModel = stepUsesModel(step);
    const prompt = usesModel ? prompts.get(step.assistant_id) : "";
    const sends = step === sender;
    if (prompt === undefined || !supported(step, sends)) return null;

    const id = `s${order}`;
    const stepNumber = t("flows_step_label_unnamed", { order });
    const lines = [stepNumber];
    // A Word template reads its bound fields, never the configured step input.
    const inputs = sends
      ? { input: t("flows_step_deliverable") }
      : step.output_mode === "template_fill"
        ? undefined
        : stepInputLabels(step, t);
    const output = outputFormat(step, t);
    const operation = sends ? t("flows_diagram_sender") : outputModeLabel(step.output_mode, t);
    // The picture describes the outgoing body, which can differ from the step result.
    const result =
      step.output_mode === "http_post" ? (output ?? operation) : producesLabel(step, t);
    lines.push((inputs ? inputs.input + " → " : "") + result);
    const mode = step.review_policy?.mode;
    const review = mode && t(mode === "edit" ? "flows_review_edit" : "flows_review_view");
    if (review) lines.push(review);
    const counts = usesModel && resourcesByAssistant?.get(step.assistant_id);
    const resources = counts ? resourceLabels(counts, t) : [];
    nodes.set(id, {
      id,
      kind: "step",
      lines,
      order,
      details: {
        ...inputs,
        ...(output && { output }),
        operation,
        ...(review && { review }),
        ...(resources.length > 0 && { resources }),
        ...(step.output_mode === "http_post" && { external: t("flows_diagram_post") })
      }
    });

    const { reads, unresolved } = sends
      ? senderReadSummary(step, ordered, canRead)
      : stepReadSummary(step, ordered, prompt, checks);
    if (unresolved) return null;
    for (const read of reads) {
      let source: string;
      if (read.kind === "step") {
        if (!read.step) return null;
        source = `s${read.order}`;
      } else {
        // Distinguish external sources by their receiving step. The short catalog
        // labels leave room for two-digit step numbers in the SVG.
        const shared = read.kind === "flow_input";
        source = shared ? "material" : `${read.kind}${order}`;
        const label = shared
          ? readLabel(read, t)
          : `${t(read.kind === "tool" ? "flows_diagram_mcp" : "flows_diagram_get")} · ${stepNumber}`;
        nodes.set(source, { id: source, kind: "source", lines: [label] });
      }
      edges.push(
        sends ? { source, target: id, label: t("flows_diagram_header") } : { source, target: id }
      );
    }
  }

  // A run-result sender takes the delivery as a whole. Its configured input
  // source is ignored. Only its headers can read an earlier step directly.
  if (deliverables.length) {
    const formats = new Set(deliverables.map((step) => formatLabel(step.output_type, t)));
    nodes.set("delivery", {
      id: "delivery",
      kind: "delivery",
      lines: [t("flows_step_deliverable")],
      details: { output: [...formats].join(", ") }
    });
    for (const step of deliverables)
      edges.push({ source: `s${step.step_order}`, target: "delivery" });
    if (sender) edges.push({ source: "delivery", target: `s${sender.step_order}` });
  }
  return {
    title: t("flows_diagram_revision", { revision }),
    description: t("flows_diagram_description"),
    nodes: [...nodes.values()],
    edges
  };
}
