/**
 * What a flow's steps read and the orders the editor sends, derived from the
 * definition and, for an AI step, its assistant's prompt (pure,
 * unit-tested). The core is the authority on reads: this mirrors the
 * reference editor's reading of a step's bindings, input source and prompt
 * (`flowInputBindings.ts`, `flowStepMaterial.ts` in apps/web) for display.
 * The prompt lives on the step assistant, so the caller passes it in.
 */
import type { TextPlace } from "./editor/request-preview";
import {
  canReadDocumentText,
  readDeliverable,
  readRuntimeInput,
  readSpeakerMapping,
  readTextProcessingMode,
  sendsRunResult,
  sourceRefStepOrder,
  stepDeliversArtifact
} from "./editor/step-configs";
import type { FlowPublic, FlowStep, FlowStepSlot } from "./flows-api";

/** One source a step reads. */
export type StepRead =
  /** What the run is given: the uploaded material, the run form, system values. */
  | { kind: "flow_input" }
  /** An earlier step by its 1-based order; `step` is null when no such step exists. */
  | { kind: "step"; order: number; step: FlowStep | null }
  /** A web address fetched when the step runs. */
  | { kind: "http" }
  /** An MCP tool called when the step runs. */
  | { kind: "tool" };

/** The flow's steps in run order. */
export function stepsInOrder(flow: Pick<FlowPublic, "steps">): FlowStep[] {
  return [...flow.steps].sort((a, b) => a.step_order - b.step_order);
}

/** A step's name: what its author called it (`user_description`), or null for none. */
export function stepName(step: Pick<FlowStep, "user_description">): string | null {
  return step.user_description?.trim() || null;
}

const TOKEN = /\{\{\s*([^{}]+?)\s*\}\}/g;
/** A complete template path head, as in runtime_step_alias_order. A name can start with step_2_. */
export const STEP_ALIAS = /^step_(0|[1-9][0-9]*)$/;
/** A read of a step a change removed, as the reference editor marks it (`step_2_deleted`). */
export const DELETED_STEP_ALIAS = /^step_(\d+)_deleted$/;

/** FlowVariableResolver sets these before adding step names. Other aliases depend on the payload. */
export function runtimeRead(token: string, place?: TextPlace) {
  if (token === "datum" || (token === "section_index" && place?.sectionIndex)) return "generated";
  if (token === "flow" || token === "flow_input") return "flow_input";
  if (token === "föregående_steg") return "previous";
  return null;
}

/** The references a template reads (`{{step_2.output.text}}` reads `step_2.output.text`). */
export function tokensOf(template: string): string[] {
  return [...template.matchAll(TOKEN)].map((match) => match[1]!.trim());
}

/**
 * The first `{{` of a template that no `}}` closes, from the braces to the end
 * of its word (`{{transkribering}`), or null. The core sends it as plain text.
 * With `caret`, the one being typed there is left out: it is not a mistake
 * until the text moves past it.
 */
export function unclosedReference(template: string, caret?: number): string | null {
  let at = 0;
  for (const part of templateParts(template)) {
    if (part.kind === "read") {
      at += part.raw.length;
      continue;
    }
    for (const open of part.text.matchAll(/\{\{\s*[^\s{]*/g)) {
      const start = at + open.index;
      if (caret !== undefined && caret > start && caret <= start + open[0].length) continue;
      if (part.text.slice(open.index).includes("}}")) break;
      return open[0];
    }
    at += part.text.length;
  }
  return null;
}

/**
 * A template as its text and the references in it, in order. A reference
 * keeps the text it was written as (`raw`, `{{ step_2.output.text }}`), so
 * the parts join back into the template.
 */
export type TemplatePart =
  { kind: "text"; text: string } | { kind: "read"; token: string; raw: string };

export function templateParts(template: string): TemplatePart[] {
  const parts: TemplatePart[] = [];
  let cursor = 0;
  for (const match of template.matchAll(TOKEN)) {
    const start = match.index ?? 0;
    if (start > cursor) parts.push({ kind: "text", text: template.slice(cursor, start) });
    parts.push({ kind: "read", token: match[1]!.trim(), raw: match[0] });
    cursor = start + match[0].length;
  }
  if (cursor < template.length) parts.push({ kind: "text", text: template.slice(cursor) });
  return parts;
}

/**
 * What one reference of a step reads: an earlier step (by its alias, by its
 * name, or as the step before), a step a change removed or one that is not
 * earlier, a generated value, or what the run is given.
 */
export type ReadTarget =
  | { kind: "step"; order: number; via: "alias" | "name" | "previous" }
  | { kind: "deleted"; order: number }
  | { kind: "not_earlier"; order: number }
  | { kind: "generated" }
  | { kind: "flow_input" };

export function readTarget(
  token: string,
  step: Pick<FlowStep, "step_order">,
  steps: readonly FlowStep[],
  place?: TextPlace
): ReadTarget {
  const runtime = runtimeRead(token, place);
  if (runtime === "generated" || runtime === "flow_input") return { kind: runtime };
  const head = token.split(".", 1)[0]!.trim();
  const alias = STEP_ALIAS.exec(head);
  const order = alias ? Number(alias[1]) : null;
  if (order !== null && order > 0 && order < step.step_order)
    return { kind: "step", order, via: "alias" };
  const earlier = steps
    .filter((candidate) => candidate.step_order < step.step_order)
    .sort((a, b) => a.step_order - b.step_order);
  if (runtime === "previous") {
    const previous = earlier.at(-1);
    return previous
      ? { kind: "step", order: previous.step_order, via: "previous" }
      : { kind: "flow_input" };
  }
  // Earlier results occupy their aliases before names are registered. Legacy
  // names can otherwise resemble a removed reference or a future alias.
  // Templates resolve one path segment at a time. Only a direct source
  // reference (sourceRefStepOrder) can name a step containing a dot.
  if (head === token && order !== step.step_order && !place?.sourceRef) {
    const named = earlier.find((candidate) => stepName(candidate) === token);
    if (named) return { kind: "step", order: named.step_order, via: "name" };
  }
  const removed = DELETED_STEP_ALIAS.exec(head);
  if (removed) return { kind: "deleted", order: Number(removed[1]) };
  return order === null ? { kind: "flow_input" } : { kind: "not_earlier", order };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The bindings' question and the step aliases its source refs name. */
function bindingsOf(step: FlowStep): { question: string; refs: string[] } {
  const bindings = isRecord(step.input_bindings) ? step.input_bindings : {};
  const question = typeof bindings.question === "string" ? bindings.question : "";
  const refs = Array.isArray(bindings.source_refs)
    ? bindings.source_refs.flatMap((ref) =>
        isRecord(ref) && typeof ref.step_ref === "string" ? [ref.step_ref.trim()] : []
      )
    : [];
  return { question, refs };
}

/** The whole-reference arguments of a tool step (`{{step_2.output.text}}`). */
function toolArgumentTokens(step: FlowStep): string[] {
  const config = isRecord(step.input_config) ? step.input_config : {};
  const tool = isRecord(config.tool) ? config.tool : {};
  const args = isRecord(tool.arguments) ? tool.arguments : {};
  return Object.values(args).flatMap((value) => (typeof value === "string" ? tokensOf(value) : []));
}

/** What a Word step's fields read (`output_config.bindings`). */
function templateFieldTokens(step: FlowStep): string[] {
  if (step.output_mode !== "template_fill") return [];
  const config = isRecord(step.output_config) ? step.output_config : {};
  const bindings = isRecord(config.bindings) ? config.bindings : {};
  return Object.values(bindings).flatMap((value) =>
    typeof value === "string" ? tokensOf(value) : []
  );
}

/**
 * What an HTTP call reads: the texts the core fills in (`interpolated_template_sites`):
 * its address, its body when that is a template, and what it sends in headers
 * (`headerTokens`).
 */
function callTokens(call: unknown): string[] {
  if (!isRecord(call)) return [];
  const body = isRecord(call.body) ? call.body : {};
  return [
    ...[
      call.url,
      body.mode === "json_template" || body.mode === "text_template" ? body.template : null
    ].flatMap((text) => (typeof text === "string" ? tokensOf(text) : [])),
    ...headerTokens(call)
  ];
}

/**
 * What a call sends in headers reads: the header name or user name its
 * credential goes under, and the values of its headers that are not secret.
 * A row without a name is no header: the core does not send it.
 */
function headerTokens(call: Record<string, unknown>): string[] {
  const auth = isRecord(call.auth) ? call.auth : {};
  const credentialName =
    auth.mode === "api_key" ? auth.header_name : auth.mode === "basic_auth" ? auth.username : null;
  const headers = Array.isArray(call.custom_headers) ? call.custom_headers : [];
  return [
    ...(typeof credentialName === "string" ? tokensOf(credentialName) : []),
    ...headers.flatMap((header) =>
      isRecord(header) &&
      typeof header.name === "string" &&
      header.name.trim() !== "" &&
      header.secret !== true &&
      typeof header.value === "string"
        ? tokensOf(header.value)
        : []
    )
  ];
}

/**
 * What one reference in a step's webhook reads. The core fills the webhook in
 * once the step has answered, as for the step after it (`config_channel`):
 * the step before is then the step's own answer, which is no read of an
 * earlier step (null), and so are its alias and its name.
 */
function webhookTarget(
  token: string,
  step: FlowStep,
  steps: readonly FlowStep[]
): ReadTarget | null {
  const target = readTarget(token, { step_order: step.step_order + 1 }, steps);
  return target.kind === "step" && target.order === step.step_order ? null : target;
}

/**
 * What the step that sends the run's result reads in its own right: the
 * earlier steps what it sends in headers names (`headerTokens`), in run
 * order, then the run's input once when a header reads it, each read as the
 * core fills them in (`webhookTarget`). The result it sends is not a read,
 * and its address takes no reference (`runResultUrlFixed`).
 */
export function senderReads(sender: FlowStep, steps: readonly FlowStep[]): StepRead[] {
  return senderReadSummary(sender, steps).reads;
}

// Cards can show partial reads. A diagram needs every reference resolved.
export type CanRead = (token: string, order: number, place?: TextPlace) => boolean;

export function senderReadSummary(sender: FlowStep, steps: readonly FlowStep[], canRead?: CanRead) {
  let unresolved = false;
  const config = isRecord(sender.output_config) ? sender.output_config : {};
  const reads = new Map<number, FlowStep | null>();
  let readsFlowInput = false;
  for (const token of headerTokens(config)) {
    if (canRead && !canRead(token, sender.step_order + 1)) unresolved = true;
    const target = webhookTarget(token, sender, steps);
    if (target?.kind === "not_earlier" || target?.kind === "deleted") unresolved = true;
    if (target?.kind === "step") {
      reads.set(target.order, steps.find((step) => step.step_order === target.order) ?? null);
    } else if (target?.kind === "deleted" && !reads.has(target.order)) {
      reads.set(target.order, null);
    } else if (target?.kind === "flow_input") {
      readsFlowInput = true;
    }
  }
  return {
    unresolved,
    reads: [
      ...[...reads]
        .sort(([a], [b]) => a - b)
        .map(([order, step]) => ({ kind: "step" as const, order, step })),
      ...(readsFlowInput ? [{ kind: "flow_input" as const }] : [])
    ]
  };
}

type ReadFacts = {
  unresolved: boolean;
  /** Earlier steps named in the step's bindings or tool arguments (alias or name). */
  named: Set<number>;
  /** Earlier steps read by position: the previous step, or all earlier ones. */
  implicit: Set<number>;
  /** Steps a change removed that the bindings still name (`step_2_deleted`). */
  deleted: Set<number>;
  readsFlowInput: boolean;
  extra: StepRead[];
};

/** A step's prompt by its assistant id, for the steps whose assistant has been read. */
export type StepPrompts = ReadonlyMap<string, string>;

function readFacts(
  step: FlowStep,
  steps: readonly FlowStep[],
  prompt = "",
  canRead?: CanRead
): ReadFacts {
  const earlier = steps
    .filter((candidate) => candidate.step_order < step.step_order)
    .sort((a, b) => a.step_order - b.step_order);
  const facts: ReadFacts = {
    unresolved: false,
    named: new Set(),
    implicit: new Set(),
    deleted: new Set(),
    readsFlowInput: false,
    extra: []
  };
  const readPrevious = () => {
    const previous = earlier.at(-1);
    if (previous) facts.implicit.add(previous.step_order);
    else facts.readsFlowInput = true;
  };

  const read = (target: ReadTarget | null) => {
    switch (target?.kind) {
      case "deleted":
        facts.deleted.add(target.order);
        break;
      case "not_earlier":
        facts.unresolved = true;
        break;
      case "step":
        if (target.via === "previous") facts.implicit.add(target.order);
        else facts.named.add(target.order);
        break;
      case "flow_input":
        facts.readsFlowInput = true;
        break;
    }
  };
  const readReference = (token: string, place?: TextPlace) => {
    if (canRead && !canRead(token, step.step_order, place)) facts.unresolved = true;
    read(readTarget(token, step, steps, place));
  };
  const readToken = (token: string) => readReference(token);

  // The core fills a Word step from its fields alone: it never calls the
  // step's assistant, so the prompt is not read (an assistant can be shared
  // with a step whose prompt it is), and never resolves its input source or
  // bindings (`OUTPUT_MODES_WITHOUT_STEP_INPUT`).
  if (step.output_mode === "template_fill") {
    templateFieldTokens(step).forEach(readToken);
    return facts;
  }
  // The prompt, an HTTP call's texts and a tool's arguments are read whatever
  // the step's material is: the core fills them all in.
  const place = {
    sectionIndex: readTextProcessingMode(step.input_config) === "process_each_section"
  };
  tokensOf(prompt).forEach((token) => readReference(token, place));
  if (step.input_source === "tool") toolArgumentTokens(step).forEach(readToken);
  if (step.input_source === "http_get") callTokens(step.input_config).forEach(readToken);
  if (step.output_mode === "http_post") {
    callTokens(step.output_config).forEach((token) => {
      if (canRead && !canRead(token, step.step_order + 1)) facts.unresolved = true;
      read(webhookTarget(token, step, steps));
    });
  }
  const { question, refs } = bindingsOf(step);
  if (question.trim() || refs.length > 0) {
    const questionPlace = { documentText: canReadDocumentText(step) };
    tokensOf(question).forEach((token) => readReference(token, questionPlace));
    // Source refs select a result directly. Only the question interpolates a template.
    for (const stepRef of refs) {
      const order = sourceRefStepOrder({ stepRef }, earlier);
      if (order !== null && order > 0 && order < step.step_order) facts.named.add(order);
      else {
        facts.unresolved = true;
        const removed = DELETED_STEP_ALIAS.exec(stepRef);
        if (removed) facts.deleted.add(Number(removed[1]));
      }
    }
    return facts;
  }
  // Without a binding the runner combines uploads with the configured source.
  if (readRuntimeInput(step.input_config).enabled) facts.readsFlowInput = true;
  switch (step.input_source) {
    case "previous_step":
      readPrevious();
      break;
    case "all_previous_steps":
      if (earlier.length === 0) facts.readsFlowInput = true;
      earlier.forEach((candidate) => facts.implicit.add(candidate.step_order));
      break;
    case "flow_input":
      facts.readsFlowInput = true;
      break;
    case "http_get":
      facts.extra.push({ kind: "http" });
      break;
    case "tool":
      facts.extra.push({ kind: "tool" });
      break;
  }
  return facts;
}

/**
 * What a step reads, each source once: earlier steps in run order first,
 * then the run's input, the web or a tool. Bindings, when the step has
 * any, decide its material alone; otherwise its input source does. What
 * its prompt (`prompts`, by assistant id), its HTTP calls and its tool's
 * arguments read comes on top. Document names and speaker settings can
 * also read the form. A Word step uses its bound fields for the contents,
 * never its input source or its assistant's prompt.
 */
export function stepReads(
  step: FlowStep,
  steps: readonly FlowStep[],
  prompts: StepPrompts = new Map()
): StepRead[] {
  return stepReadSummary(step, steps, prompts.get(step.assistant_id)).reads;
}

/** Form reads outside the step's contents (step_lineage). A file name
 * accepts only flow_input.<field>, even when the document is a template. */
function configuredFormFields(step: FlowStep): string[] | null {
  if (step.output_mode === "speaker_mapping") {
    const { participantsField, speakerCountField } = readSpeakerMapping(step.output_config);
    return [participantsField, speakerCountField].flatMap((field) => (field ? [field.trim()] : []));
  }
  if (!stepDeliversArtifact(step)) return [];
  const fileName = readDeliverable(step.output_config)?.file_name;
  if (!fileName) return [];
  const fields: string[] = [];
  for (const part of templateParts(fileName)) {
    if (part.kind === "text") {
      if (part.text.includes("{{") || part.text.includes("}}")) return null;
      continue;
    }
    const [head, field, extra] = part.token.split(".").map((segment) => segment.trim());
    if (head !== "flow_input" || !field || extra !== undefined) return null;
    fields.push(field);
  }
  return fields;
}

export function stepReadSummary(
  step: FlowStep,
  steps: readonly FlowStep[],
  prompt = "",
  checks?: { canRead: CanRead; formFields: ReadonlySet<string> }
) {
  const facts = readFacts(step, steps, prompt, checks?.canRead);
  const fields = configuredFormFields(step);
  if (!fields || (checks && fields.some((field) => !checks.formFields.has(field)))) {
    facts.unresolved = true;
  } else if (fields.length) {
    facts.readsFlowInput = true;
  }
  const orders = new Set([...facts.named, ...facts.implicit]);
  // Resolve all reads in one pass, keeping the first match for each order.
  const byOrder = new Map<number, FlowStep>();
  for (const candidate of steps) {
    if (byOrder.size === orders.size) break;
    const order = candidate.step_order;
    if (orders.has(order) && !byOrder.has(order)) byOrder.set(order, candidate);
  }
  // A deleted reference alone must stay missing even if its number was reused.
  for (const order of facts.deleted) orders.add(order);
  const reads: StepRead[] = [...orders]
    .sort((a, b) => a - b)
    .map((order) => ({ kind: "step" as const, order, step: byOrder.get(order) ?? null }));
  if (facts.readsFlowInput) reads.push({ kind: "flow_input" });
  return {
    reads: [...reads, ...facts.extra],
    unresolved: facts.unresolved || facts.deleted.size > 0
  };
}

/**
 * The later steps that name a step in their bindings, tool arguments,
 * prompt, Word fields or HTTP call, in run order: removing the step leaves them without it. A step that reads
 * "the previous step" reads whichever step comes before it after a change.
 */
export function stepReaders(
  step: FlowStep,
  steps: readonly FlowStep[],
  prompts: StepPrompts = new Map()
): FlowStep[] {
  return steps
    .filter((later) => later.step_order > step.step_order)
    .filter((later) =>
      readFacts(later, steps, prompts.get(later.assistant_id)).named.has(step.step_order)
    )
    .sort((a, b) => a.step_order - b.step_order);
}

/**
 * The later steps that read a step, by name or by place (the previous step,
 * all earlier ones), in run order: where its result goes next in the flow.
 * Only the steps' saved fields count, not their prompts, which are read apart
 * from the flow. The step that sends the run's result counts only where its
 * headers name the step (`senderReads`): the result it sends is not a read.
 */
export function stepReadersByNameOrPlace(step: FlowStep, steps: readonly FlowStep[]): FlowStep[] {
  return steps
    .filter((later) => later.step_order > step.step_order)
    .filter((later) => {
      if (sendsRunResult(later)) {
        return senderReads(later, steps).some(
          (read) => read.kind === "step" && read.step !== null && read.order === step.step_order
        );
      }
      const facts = readFacts(later, steps);
      return facts.named.has(step.step_order) || facts.implicit.has(step.step_order);
    })
    .sort((a, b) => a.step_order - b.step_order);
}

const slotOf = (step: FlowStep): FlowStepSlot => ({ step_id: step.id ?? null });

/**
 * The step order with one step moved `delta` places (-1 up, +1 down), or
 * null when it cannot move that way.
 */
export function orderWithMove(
  steps: readonly FlowStep[],
  stepId: string,
  delta: -1 | 1
): FlowStepSlot[] | null {
  const ordered = [...steps].sort((a, b) => a.step_order - b.step_order);
  const from = ordered.findIndex((step) => step.id === stepId);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= ordered.length) return null;
  const moved = [...ordered];
  [moved[from], moved[to]] = [moved[to]!, moved[from]!];
  return moved.map(slotOf);
}

/** The step order without one step: the core removes a saved step its order leaves out. */
export function orderWithout(steps: readonly FlowStep[], stepId: string): FlowStepSlot[] {
  return [...steps]
    .sort((a, b) => a.step_order - b.step_order)
    .filter((step) => step.id !== stepId)
    .map(slotOf);
}

/** The step order with the first new step (`new_steps[0]`) at 1-based `position`. */
export function orderWithNewStep(steps: readonly FlowStep[], position: number): FlowStepSlot[] {
  const ordered = [...steps].sort((a, b) => a.step_order - b.step_order).map(slotOf);
  const at = Math.min(Math.max(position - 1, 0), ordered.length);
  return [...ordered.slice(0, at), { new_step: 0 }, ...ordered.slice(at)];
}
