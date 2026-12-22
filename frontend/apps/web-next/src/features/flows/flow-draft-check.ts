/**
 * What would stop a draft from being published, per step: the reference
 * editor's draft check (`FlowDraftCheck.svelte`, `flowStepConfigValidation.ts`
 * and `getFlowStepValidationIssues` in apps/web) over the saved draft. The
 * core already refused anything a draft save refuses; these are the rules
 * publication adds, judged with what the core answers for the draft: its step
 * assistants (the model each AI step uses), its tool options (which tools
 * the space allows and what they require) and its classification preview.
 * Pure and unit-tested.
 */
import { stepConnections } from "./chat/connections";
import { httpAnchor, type FieldAnchor } from "./editor/field-problems";
import { readMeaning, readTone, type ReadMeaning, type TextPlace } from "./editor/request-preview";
import {
  FILE_INPUT_TYPES,
  canReadDocumentText,
  hasHttpConfig,
  hasUnderlag,
  headerSent,
  isStructuredTemplateBinding,
  readHttpConfig,
  readInputBindings,
  readRuntimeInput,
  readSpeakerMapping,
  readTemplateFill,
  readTextProcessingMode,
  readToolConfig,
  sendsRunResult,
  toolArguments
} from "./editor/step-configs";
import {
  boundFormField,
  chainIssue,
  formFieldFitsArgument,
  outputModeIssue,
  optionalUploadAdvice,
  stepUsesModel,
  templateReadiness,
  type ChainIssue,
  type OutputModeIssue
} from "./editor/step-rules";
import {
  isJsonObject,
  objectOf,
  type FlowAssistant,
  type StepClassification,
  type ToolOption
} from "./editor/step-types";
import { formFieldsOf } from "./editor/step-variables";
import type { FlowPublic, FlowStep } from "./flows-api";
import { flowDeliverables } from "./flow-deliverables";
import { tokensOf } from "./flow-steps";
import {
  flowTakesAudio,
  liveModelState,
  speakerServiceState,
  speakersRequired,
  speakerStepLacksTranscript,
  transcriptionModelMissing,
  transcriptionSettingsOf,
  usableSpeakerServices,
  type TranscriptionResources
} from "./flow-transcription";

/** A reference in a step that reads nothing the run has, and what it names. */
export type UnreadReference = { token: string; meaning: ReadMeaning };

export type StepProblem =
  | { code: "chain"; issue: ChainIssue }
  | { code: "output_mode"; issue: OutputModeIssue }
  | { code: "name_missing" }
  | { code: "prompt_missing" }
  | { code: "http_url_missing"; anchor: FieldAnchor }
  | { code: "http_credential_missing"; anchor: FieldAnchor }
  | { code: "tool_missing" }
  | { code: "tool_unavailable" }
  | { code: "tool_refused"; refusal: NonNullable<ToolOption["refusal"]> }
  | { code: "tool_arguments_missing"; names: string[] }
  /** Fixed argument values the tool's input schema refuses. */
  | { code: "tool_arguments_invalid"; names: string[] }
  | { code: "template_missing" }
  /** The Word fields, by their tags, that nothing fills. */
  | { code: "template_unbound"; names: string[] }
  | { code: "template_orphaned" }
  | { code: "template_structured" }
  | { code: "speaker_participants_missing" }
  /** No step transcribes audio before the step that names the speakers. */
  | { code: "speaker_transcript_missing" }
  | { code: "model_missing" }
  /** Every reference in one field of the step that reads nothing the run has. */
  | { code: "reference"; anchor: FieldAnchor; reads: UnreadReference[] }
  | { code: "classification"; violation: NonNullable<StepClassification["violation"]> }
  /** The last step sends the run's result, and the run delivers nothing for it to send. */
  | { code: "run_result_no_deliverables" };

export type FlowProblem =
  | { code: "no_steps" }
  | { code: "transcription_model_missing" }
  /**
   * No service labels the speakers the flow asks for: a step names them, or
   * (`switchable`) the flow's own setting asks for them and can be switched off.
   */
  | { code: "speaker_service_missing"; switchable?: true }
  | { code: "live_model_unavailable" };

export type DraftCheck = {
  flow: FlowProblem[];
  steps: { step: FlowStep; problems: StepProblem[] }[];
};

/** What the core answered for the draft; a part not answered yet is left out of the check. */
export type DraftFacts = {
  assistants: ReadonlyMap<string, FlowAssistant>;
  toolOptions: readonly ToolOption[] | null;
  classification: readonly StepClassification[] | null;
  /** The space's transcription models and services. */
  transcription: TranscriptionResources;
};

/** The editor field that fixes a problem, for "Öppna steget" to focus; null for the step's top. */
export function problemAnchor(problem: StepProblem): FieldAnchor | null {
  switch (problem.code) {
    case "chain":
      return "input_source";
    case "output_mode":
      return "output_mode";
    case "name_missing":
      return "user_description";
    case "prompt_missing":
      return "prompt";
    case "http_url_missing":
    case "http_credential_missing":
    case "reference":
      return problem.anchor;
    case "tool_missing":
    case "tool_unavailable":
    case "tool_refused":
    case "tool_arguments_missing":
    case "tool_arguments_invalid":
      return "input_config.tool";
    case "template_missing":
    case "template_orphaned":
      return "output_config.template";
    case "template_unbound":
    case "template_structured":
      return "output_config.template.fields";
    case "speaker_participants_missing":
      return "output_config.speaker_mapping";
    case "speaker_transcript_missing":
      return null;
    case "model_missing":
      return "completion_model";
    case "classification":
    case "run_result_no_deliverables":
      return null;
  }
}

/**
 * The references of a step, per field: the
 * places publish reads them (`_validate_template_reads`,
 * `_validate_binding_references` and the tool's rule in the core). Its
 * instruction only when the step runs a model, its underlag, its tool
 * arguments and the texts of its HTTP call. A webhook is built once the step
 * has answered, so it reads the step's own result too. A Word step's fields
 * are the template rule's (`template_unbound`).
 */
function referenceSites(step: FlowStep, assistant: FlowAssistant | undefined) {
  const sites: { anchor: FieldAnchor; tokens: string[]; order: number; place?: TextPlace }[] = [];
  if (stepUsesModel(step) && assistant) {
    sites.push({
      anchor: "prompt",
      tokens: tokensOf(assistant.prompt?.text ?? ""),
      order: step.step_order,
      place: { sectionIndex: readTextProcessingMode(step.input_config) === "process_each_section" }
    });
  }
  // The step that sends the run's result reads no underlag: Eneo builds what it sends.
  const bindings = sendsRunResult(step) ? null : readInputBindings(step.input_bindings);
  if (bindings?.status === "valid") {
    sites.push({
      anchor: "input_bindings",
      tokens: tokensOf(bindings.question),
      order: step.step_order,
      place: { documentText: canReadDocumentText(step) }
    });
    sites.push({
      anchor: "input_bindings",
      tokens: bindings.sourceRefs.map((ref) => ref.stepRef),
      order: step.step_order,
      place: { sourceRef: true }
    });
  }
  const tool = step.input_source === "tool" ? readToolConfig(step.input_config) : null;
  if (tool) {
    sites.push({
      anchor: "input_config.tool",
      tokens: Object.values(tool.arguments).flatMap((value) =>
        typeof value === "string" ? tokensOf(value) : []
      ),
      order: step.step_order
    });
  }
  const calls = [
    step.input_source === "http_get" && hasHttpConfig(step.input_config)
      ? { base: "input_config.http" as const, config: step.input_config, order: step.step_order }
      : null,
    step.output_mode === "http_post" && hasHttpConfig(step.output_config)
      ? {
          base: "output_config.http" as const,
          config: step.output_config,
          order: step.step_order + 1
        }
      : null
  ];
  for (const call of calls) {
    if (!call) continue;
    const http = readHttpConfig(
      call.config,
      call.base === "input_config.http" ? "input" : "output"
    );
    const at = (anchor: FieldAnchor, texts: string[]) =>
      sites.push({ anchor, tokens: texts.flatMap(tokensOf), order: call.order });
    at(call.base, [http.url]);
    at(httpAnchor(call.base, "auth"), [
      http.auth.mode === "api_key" ? http.auth.header_name : "",
      http.auth.mode === "basic_auth" ? http.auth.username : ""
    ]);
    at(
      httpAnchor(call.base, "more"),
      http.custom_headers.flatMap((header) =>
        headerSent(header) && !header.secret && typeof header.value === "string"
          ? [header.value]
          : []
      )
    );
    if (http.body.mode === "json_template" || http.body.mode === "text_template") {
      at(httpAnchor(call.base, "body"), [http.body.template ?? ""]);
    }
  }

  return sites;
}

/** Show direct references separately from implicit source reads and call history. */
export function runInputReads(
  flow: Pick<FlowPublic, "steps" | "metadata_json">,
  assistants: DraftFacts["assistants"]
) {
  const calls = new Map<FlowStep, FieldAnchor>();
  const readers = new Map<string, { meaning: ReadMeaning; orders: Set<number> }>();
  let readsText = false;
  let readsJson = false;
  for (const step of flow.steps) {
    for (const site of referenceSites(step, assistants.get(step.assistant_id))) {
      if (site.place?.sourceRef) continue;
      for (const token of site.tokens) {
        const meaning = readMeaning(token, site.order, flow, site.place);
        const { kind } = meaning;
        if (
          kind === "flow_input" &&
          (site.anchor === "input_config.tool" ||
            site.anchor.startsWith("input_config.http") ||
            site.anchor.startsWith("output_config.http"))
        ) {
          calls.set(step, site.anchor);
        }
        const path = token
          .split(".")
          .map((part) => part.trim())
          .join(".");
        const json =
          kind === "input_json" ||
          (kind === "run_value" &&
            /^(?:indata_json(?:\.|$)|(?:flow_input|flow\.input)\.(?:json|structured)(?:\.|$))/.test(
              path
            ));
        if (json) readsJson = true;
        else if (kind === "input_text") readsText = true;
        else if (kind !== "form_field") continue;
        // A field can be read by its bare name or by either qualified path.
        // Two fields with the same display label must remain separate.
        const qualified = path.replace(/^flow\.input\./, "flow_input.");
        const key =
          kind === "form_field" && !qualified.includes(".")
            ? `flow_input.${qualified}`
            : kind === "input_text"
              ? "flow_input.text"
              : qualified;
        const reader = readers.get(key) ?? { meaning, orders: new Set<number>() };
        reader.orders.add(step.step_order);
        readers.set(key, reader);
      }
    }
  }
  // resolve_input_source_text prefers text over the serialized payload.
  const textDefault =
    readsText && (readsJson || formFieldsOf(flow).length > 0)
      ? flow.steps.find(
          (step) =>
            step.input_source === "flow_input" &&
            (step.input_type === "text" ||
              step.input_type === "any" ||
              step.input_type === "json") &&
            step.output_mode !== "template_fill" &&
            !sendsRunResult(step) &&
            !hasUnderlag(step.input_bindings)
        )
      : undefined;
  return {
    calls,
    shared: [...readers].filter(([, reader]) => reader.orders.size > 1),
    explicitInput: readsText || readsJson,
    uploadOnly: flow.steps.filter((step) => {
      const assistant = assistants.get(step.assistant_id);
      return (
        assistant &&
        optionalUploadAdvice(
          step,
          assistant.prompt?.text ?? "",
          flow,
          step.step_order,
          readsText || readsJson
        ) === "only"
      );
    }),
    textDefault
  };
}

function unreadReferences(
  step: FlowStep,
  flow: Pick<FlowPublic, "steps" | "metadata_json">,
  assistant: FlowAssistant | undefined
): StepProblem[] {
  const sites = referenceSites(step, assistant);
  const unread = new Map<FieldAnchor, UnreadReference[]>();
  for (const site of sites) {
    for (const token of new Set(site.tokens)) {
      const meaning = readMeaning(token, site.order, flow, site.place);
      if (readTone(meaning) === "reads") continue;
      const reads = unread.get(site.anchor) ?? [];
      if (!reads.some((read) => read.token === token)) reads.push({ token, meaning });
      unread.set(site.anchor, reads);
    }
  }
  return [...unread].map(([anchor, reads]) => ({ code: "reference", anchor, reads }));
}

/** What publish checks of a fixed argument's value against its property schema. */
const JSON_TYPES: Record<string, (value: unknown) => boolean> = {
  string: (value) => typeof value === "string",
  number: (value) => typeof value === "number",
  integer: (value) => Number.isInteger(value),
  boolean: (value) => typeof value === "boolean",
  array: (value) => Array.isArray(value),
  object: isJsonObject,
  null: (value) => value === null
};

/**
 * Whether a fixed argument value fits its property in the tool's input
 * schema: its type, its allowed values and its bounds. A reference is read
 * when the step runs and is judged then.
 */
// ponytail: type, enum and bounds only; publish runs the full JSON Schema
// (`check_fixed_tool_properties`). Add rules here when an author meets one.
function fitsProperty(value: unknown, property: unknown): boolean {
  if (typeof value === "string" && tokensOf(value).length > 0) return true;
  const schema = objectOf(property);
  const types = typeof schema.type === "string" ? [schema.type] : schema.type;
  if (
    Array.isArray(types) &&
    types.length > 0 &&
    !types.some((type) => typeof type !== "string" || (JSON_TYPES[type]?.(value) ?? true))
  ) {
    return false;
  }
  if (
    Array.isArray(schema.enum) &&
    !schema.enum.some((option) => JSON.stringify(option) === JSON.stringify(value))
  ) {
    return false;
  }
  if (typeof value === "number") {
    if (typeof schema.minimum === "number" && value < schema.minimum) return false;
    if (typeof schema.maximum === "number" && value > schema.maximum) return false;
  }
  return true;
}

function stepProblems(
  step: FlowStep,
  flow: Pick<FlowPublic, "steps" | "metadata_json">,
  ordered: readonly FlowStep[],
  facts: DraftFacts
): StepProblem[] {
  const problems: StepProblem[] = [];
  const previous = ordered.filter((other) => other.step_order < step.step_order).at(-1) ?? null;
  const isLast = ordered.every((other) => other.step_order <= step.step_order);
  const chain = chainIssue(
    {
      input_source: step.input_source,
      input_type: step.input_type,
      input_bindings: step.input_bindings ?? null
    },
    step.step_order,
    previous?.output_type ?? null
  );
  if (chain) problems.push({ code: "chain", issue: chain });
  const mode = outputModeIssue(step, isLast);
  if (mode) problems.push({ code: "output_mode", issue: mode });
  if (!step.user_description?.trim()) problems.push({ code: "name_missing" });

  if (step.input_source === "http_get") {
    const url = hasHttpConfig(step.input_config)
      ? readHttpConfig(step.input_config, "input").url
      : "";
    if (!url.trim()) problems.push({ code: "http_url_missing", anchor: "input_config.http" });
  }
  if (step.output_mode === "http_post") {
    const url = hasHttpConfig(step.output_config)
      ? readHttpConfig(step.output_config, "output").url
      : "";
    if (!url.trim()) problems.push({ code: "http_url_missing", anchor: "output_config.http" });
  }
  // The auth mode is declared before the credential exists (the chat builds
  // it that way); publish waits for the key, token or password.
  const waiting = stepConnections(step).find(
    (connection) => connection.host && !connection.configured
  );
  if (waiting) problems.push({ code: "http_credential_missing", anchor: waiting.anchor });

  if (step.input_source === "tool") {
    const tool = readToolConfig(step.input_config);
    if (!tool) {
      problems.push({ code: "tool_missing" });
    } else if (facts.toolOptions) {
      const option = facts.toolOptions.find(
        (item) => item.mcp_server_id === tool.mcp_server_id && item.tool_id === tool.tool_id
      );
      if (!option) problems.push({ code: "tool_unavailable" });
      else if (option.refusal) problems.push({ code: "tool_refused", refusal: option.refusal });
      else {
        const given = (name: string) => {
          const value = tool.arguments[name];
          return value !== undefined && value !== null && value !== "";
        };
        const declared = toolArguments(option.input_schema);
        const names = declared
          .filter((argument) => argument.required && !given(argument.name))
          .map((argument) => argument.name);
        if (names.length > 0) problems.push({ code: "tool_arguments_missing", names });
        const properties = objectOf(objectOf(option.input_schema).properties);
        const invalid = declared
          .filter((argument) => {
            if (!given(argument.name)) return false;
            const value = tool.arguments[argument.name];
            // A form field's value is known by its type before the run.
            const field = boundFormField(value, flow);
            return field
              ? !formFieldFitsArgument(field.type, argument)
              : !fitsProperty(value, properties[argument.name]);
          })
          .map((argument) => argument.name);
        if (invalid.length > 0) problems.push({ code: "tool_arguments_invalid", names: invalid });
      }
    }
  }

  if (step.output_mode === "template_fill") {
    const template = readTemplateFill(step.output_config);
    if (!template.templateAssetId) {
      problems.push({ code: "template_missing" });
    } else {
      const bindings = template.bindings;
      if (Object.values(bindings).some(isStructuredTemplateBinding)) {
        problems.push({ code: "template_structured" });
      }
      // A field filled from a source the flow no longer has is as unfilled as
      // one never chosen: the editor's field count says the same.
      const unbound = templateReadiness(step, flow).unbound.filter((name) => {
        const binding = bindings[name];
        return binding === undefined || !isStructuredTemplateBinding(binding);
      });
      if (unbound.length > 0) problems.push({ code: "template_unbound", names: unbound });
      if (
        template.placeholders.length > 0 &&
        Object.keys(bindings).some((name) => !template.placeholders.includes(name))
      ) {
        problems.push({ code: "template_orphaned" });
      }
    }
  }

  if (step.output_mode === "speaker_mapping") {
    if (speakerStepLacksTranscript(step, ordered)) {
      problems.push({ code: "speaker_transcript_missing" });
    }
    const mapping = readSpeakerMapping(step.output_config);
    if (mapping.participantsField === null && !mapping.inferNames) {
      problems.push({ code: "speaker_participants_missing" });
    }
  }

  const assistant = facts.assistants.get(step.assistant_id);
  // The editor's own exception: a speaker step names speakers without an instruction.
  if (
    stepUsesModel(step) &&
    step.output_mode !== "speaker_mapping" &&
    assistant &&
    !assistant.prompt?.text?.trim()
  ) {
    problems.push({ code: "prompt_missing" });
  }
  if (stepUsesModel(step) && assistant && !assistant.completion_model) {
    problems.push({ code: "model_missing" });
  }
  problems.push(...unreadReferences(step, flow, assistant));

  if (sendsRunResult(step) && isLast) {
    const run = flowDeliverables(ordered);
    if (run.deliverables.length === 0) problems.push({ code: "run_result_no_deliverables" });
  }

  const classification =
    facts.classification?.find((item) => item.step_id === step.id) ??
    facts.classification?.find((item) => item.step_order === step.step_order);
  if (classification?.violation) {
    problems.push({ code: "classification", violation: classification.violation });
  }
  return problems;
}

/** The draft's problems: the flow's own first, then each step's in run order. */
export function checkDraft(
  flow: Pick<FlowPublic, "steps" | "metadata_json">,
  facts: DraftFacts
): DraftCheck {
  const ordered = [...flow.steps].sort((a, b) => a.step_order - b.step_order);
  const problems: FlowProblem[] = [];
  if (ordered.length === 0) problems.push({ code: "no_steps" });
  const transcription = transcriptionSettingsOf(flow.metadata_json);
  if (transcriptionModelMissing(transcription, ordered)) {
    problems.push({ code: "transcription_model_missing" });
  }
  const required = speakersRequired(ordered);
  const takesAudio = flowTakesAudio(ordered);
  // The core asks for a speaker service whenever the flow transcribes, with or
  // without an audio step (`require_chosen_speaker_service`); the setting is
  // reachable in both.
  const transcribes = takesAudio || transcription.enabled;
  const speakers = speakerServiceState(transcription, facts.transcription.services, required);
  if (required && transcribes && speakers.picked === null) {
    problems.push({ code: "speaker_service_missing" });
  } else if (
    // The core's other branch: the setting asks for speakers and the space has
    // a service to choose, but none is. A chosen service the space can no
    // longer use is refused as unavailable.
    transcription.enabled &&
    speakers.labelled &&
    transcription.speakerService.kind !== "service" &&
    usableSpeakerServices(facts.transcription.services).length > 0
  ) {
    problems.push({ code: "speaker_service_missing", switchable: true });
  }
  // The core refuses to publish a live model the space cannot stream through.
  if (takesAudio && liveModelState(transcription, facts.transcription.models).kind === "lost") {
    problems.push({ code: "live_model_unavailable" });
  }
  return {
    flow: problems,
    steps: ordered
      .map((step) => ({ step, problems: stepProblems(step, flow, ordered, facts) }))
      .filter((entry) => entry.problems.length > 0)
  };
}

/**
 * The first step when the run can give it nothing: it reads what the flow is
 * sent, but the form has no field, the step takes no files, and a later step
 * does. With no upload anywhere the run form offers a free text instead
 * (`takesFreeText`). It stops no publishing, since a step can work from its
 * instruction alone.
 */
export function stepWithoutInput(
  flow: Pick<FlowPublic, "steps" | "metadata_json">
): FlowStep | null {
  const ordered = [...flow.steps].sort((a, b) => a.step_order - b.step_order);
  const first = ordered[0];
  if (
    !first ||
    first.input_source !== "flow_input" ||
    FILE_INPUT_TYPES.has(first.input_type) ||
    hasUnderlag(first.input_bindings) ||
    readRuntimeInput(first.input_config).enabled ||
    formFieldsOf(flow).length > 0
  ) {
    return null;
  }
  return ordered.some((step) => readRuntimeInput(step.input_config).enabled) ? first : null;
}

export function problemCount(check: DraftCheck): number {
  return check.flow.length + check.steps.reduce((sum, entry) => sum + entry.problems.length, 0);
}
