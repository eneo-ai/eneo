import type { Schema } from "@/lib/api/models";
import { FILE_INPUT_TYPES, readRuntimeInput } from "./editor/step-configs";
import type { FlowSparse, FlowStep } from "./flows-api";
import { stepName, type StepRead } from "./flow-steps";

type Translate = (key: string, values?: Record<string, string | number>) => string;

const INPUT_TYPE_KEYS: Record<Schema<"FlowInputType">, string> = {
  text: "flows_input_type_text",
  json: "flows_input_type_json",
  image: "flows_input_type_image",
  audio: "flows_input_type_audio",
  document: "flows_input_type_document",
  file: "flows_input_type_file",
  any: "flows_input_type_any"
};

const OUTPUT_TYPE_KEYS: Record<Schema<"FlowOutputType">, string> = {
  text: "flows_output_type_text",
  json: "flows_output_type_json",
  pdf: "flows_output_type_pdf",
  docx: "flows_output_type_docx"
};

const RUNTIME_INPUT_KEYS: Record<Schema<"FlowRuntimeInputFormat">, string> = {
  document: "flow_runtime_input_format_document",
  audio: "flow_runtime_input_format_audio",
  file: "flow_runtime_input_format_file"
};

const OUTPUT_MODE_KEYS: Record<Schema<"FlowOutputMode">, string> = {
  pass_through: "flows_output_mode_pass_through",
  compose_text: "flows_output_mode_compose_text",
  copy_input: "flows_output_mode_copy_input",
  http_post: "flows_output_mode_http_post",
  transcribe_only: "flows_output_mode_transcribe_only",
  template_fill: "flows_output_mode_template_fill",
  render_verbatim: "flows_output_mode_render_verbatim",
  speaker_mapping: "flows_output_mode_speaker_mapping"
};

/** A value the generated types do not know yet shows as it is, never as a missing key. */
function labelOf<K extends string>(keys: Record<K, string>, value: string, t: Translate): string {
  const key = keys[value as K] as string | undefined;
  return key ? t(key) : value;
}

/** "Steg 2: Sammanfatta", or "Steg 2" for a step without a name. */
export function stepLabel(step: Pick<FlowStep, "user_description" | "step_order">, t: Translate) {
  const name = stepName(step);
  return name
    ? t("flows_step_label", { order: step.step_order, name })
    : t("flows_step_label_unnamed", { order: step.step_order });
}

export function inputTypeLabel(value: string, t: Translate): string {
  return labelOf(INPUT_TYPE_KEYS, value, t);
}

export function stepInputLabels(step: Pick<FlowStep, "input_type" | "input_config">, t: Translate) {
  const type = inputTypeLabel(step.input_type, t);
  const uploads = readRuntimeInput(step.input_config);
  if (!uploads.enabled) return { input: type };
  if (FILE_INPUT_TYPES.has(step.input_type)) {
    return { input: uploads.required ? t("flows_step_takes_required", { type }) : type };
  }
  return {
    compactInput: type + " + " + runtimeInputLabel(uploads.inputFormat, t),
    input: t("flows_step_takes_uploads", {
      type,
      format: uploads.inputFormat,
      required: uploads.required ? "yes" : "no"
    })
  };
}

/** What a flow's run asks the user to upload ("Ljud", "Dokument", "Fil"). */
export function runtimeInputLabel(value: string, t: Translate): string {
  return labelOf(RUNTIME_INPUT_KEYS, value, t);
}

/** What a flow hands back ("Text", "Word-dokument", "PDF-dokument"). */
export function outputTypeLabel(value: string, t: Translate): string {
  return labelOf(OUTPUT_TYPE_KEYS, value, t);
}

/** What a step produces: its output type and how it makes it ("Text · Bearbetas med AI"). */
export function producesLabel(step: Pick<FlowStep, "output_type" | "output_mode">, t: Translate) {
  return t("flows_step_produces_value", {
    type: labelOf(OUTPUT_TYPE_KEYS, step.output_type, t),
    mode: labelOf(OUTPUT_MODE_KEYS, step.output_mode, t)
  });
}

export function readLabel(read: StepRead, t: Translate): string {
  switch (read.kind) {
    case "flow_input":
      return t("flows_read_flow_input");
    case "http":
      return t("flows_read_http");
    case "tool":
      return t("flows_read_tool");
    case "step":
      return read.step
        ? stepLabel(read.step, t)
        : t("flows_read_step_missing", { order: read.order });
  }
}

/**
 * What a flow asks for and what it gives back, in words ("Indata: Ljud ·
 * Resultat: Word-dokument"), from the fields the list already returns. A flow
 * that takes typed text or a form has no upload to name, so only its result
 * is said.
 */
export function flowKindLine(
  flow: Pick<FlowSparse, "input_type" | "output_type">,
  t: Translate
): string | null {
  const parts = [
    flow.input_type ? t("flows_row_input", { kind: runtimeInputLabel(flow.input_type, t) }) : null,
    flow.output_type ? t("flows_row_output", { kind: outputTypeLabel(flow.output_type, t) }) : null
  ].filter((part): part is string => part !== null);
  return parts.length > 0 ? parts.join(" · ") : null;
}
