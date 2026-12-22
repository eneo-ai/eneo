import { calendarDate } from "@/lib/calendar-date";
import { EneoApiError } from "@/lib/api/errors";
import {
  parseStructuredInput,
  preservesDecimal,
  type JsonInputKey,
  type JsonValueInput
} from "./structured-input";
import type { LiveTranscriptRef } from "./recording/recording-store";
import type { RunContract, RunCreateRequest, RunFormField, RuntimeInput } from "./runs-api";

/**
 * The run form as the published run contract describes it: its fields in
 * order, what a value must be to be accepted, the files each step takes, what
 * blocks a run before it starts, and the request that starts it. The checks
 * mirror the core's own (`flow_run_input_payload.py`, `flow_run_step_inputs.py`)
 * so a person hears about a problem at the field before the core refuses it;
 * the core stays the authority and its refusals land on the same fields.
 */

export type FieldValue = string | string[];
export type FormValues = Record<string, FieldValue>;

/** Field names come from the author and may match inherited object properties. */
export function formEntry<T>(entries: Record<string, T>, name: string): T | undefined {
  return Object.hasOwn(entries, name) ? entries[name] : undefined;
}

/** What keeps a form field's value from being accepted. */
export type FieldProblem = "required" | "number" | "range" | "speakerCount" | "date" | "option";

/** What keeps a step's files from being accepted. */
export type InputProblem =
  | "changed"
  | "checking"
  | "refused"
  | "required"
  | "too_many"
  | "uploading"
  | "failed"
  | "document_text";

/** One picked file of a step, from the moment it is picked until the run starts. */
export type UploadEntry = {
  key: string;
  /** Upload requirements at selection, kept through publication changes. */
  selectedFor?: RuntimeInput;
  name: string;
  size: number;
  mimetype: string;
  state: "checking" | "uploading" | "done" | "failed";
  /** Previous selection in a single-file field, kept until the step can use this upload. */
  replaces?: string;
  /** The stored file, once the upload finished. */
  fileId?: string;
  hasText?: boolean | null;
  /** Share of the bytes sent, 0 to 1, while uploading. */
  progress?: number;
  /** Why the upload failed, as a sentence. */
  problem?: string;
  /** The failure may pass (the network, a timeout, a busy server): the same file can be sent again. */
  retryable?: boolean;
  /** Not selected. The person must resolve the refusal before reviewing the run. */
  refused?: boolean;
  /**
   * A recorded part that failed and goes again by itself: when (epoch ms),
   * or null once no automatic attempt is left.
   */
  nextRetryAt?: number | null;
  /** A part of a recording made in the form, rather than a picked file. */
  recording?: RecordingPartInfo;
};

/** Which recording a recorded file belongs to, and where in it. */
export type RecordingPartInfo = {
  sessionId: string;
  /** The part's place in the recording, from 0. */
  index: number;
  durationMs: number;
  /** Its audio was streamed for live text while it was recorded. */
  streamed: boolean;
  /** The live transcript kept on the device with the recording's parts, after a reload. */
  liveTranscript?: LiveTranscriptRef;
};

export type UploadsByStep = Record<string, readonly UploadEntry[]>;

export function excludedRecordingParts(inputs: readonly RuntimeInput[], uploads: UploadsByStep) {
  const steps = new Set(inputs.map((input) => input.step_id));
  return Object.entries(uploads).flatMap(([stepId, entries]) =>
    steps.has(stepId)
      ? []
      : entries.flatMap(({ key, name, recording }) =>
          recording ? [{ stepId, key, name, recording }] : []
        )
  );
}

/**
 * Whether a file stays on the form and takes one of the step's slots: one
 * that did not fail, or a recorded part whose upload will be sent again (it
 * exists nowhere else).
 */
export function stays(entry: UploadEntry): boolean {
  return entry.state !== "failed" || Boolean(entry.recording && entry.retryable);
}

/**
 * Duration checks can delay retries of picked files but leave recording slots free.
 * `reserved` counts microphone parts the recorder has yet to hand over.
 */
export function uploadCapacity(input: RuntimeInput, entries: readonly UploadEntry[], reserved = 0) {
  let counted = 0;
  let checking = 0;
  let refusedParts = 0;
  for (const entry of entries) {
    if (entry.state === "checking") checking++;
    else if (stays(entry)) counted++;
    else if (entry.recording) refusedParts++;
  }
  const remaining = (input.max_files ?? Infinity) - counted - reserved;
  return {
    counted,
    remaining,
    // Even a refused part belongs to the recording kept on this device.
    recordingSlots: remaining - refusedParts,
    retryBlock(entry: UploadEntry) {
      // Recorded parts already hold a place, even between automatic attempts.
      if (entry.recording) return null;
      if (entry.replaces && entries.some((row) => row.key === entry.replaces && stays(row)))
        return null;
      if (reserved && remaining <= 0) return "recording";
      if (remaining <= 0) return "full";
      // In a single-file field the replacement shares the original's place.
      if (input.max_files !== 1 && checking >= remaining) return "checking";
      return null;
    }
  };
}

const MULTI_VALUE = new Set(["multiselect", "list"]);
const NUMBER = /^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$/;

/** Keep invalid drafts intact. Only translate an unambiguous decimal separator. */
export function displayRunNumber(text: string, locale: string) {
  return locale === "sv" && NUMBER.test(text.trim()) ? text.replace(".", ",") : text;
}

export function readRunNumber(text: string, locale: string) {
  if (locale !== "sv") return text;
  const normalized = text.replace(",", ".");
  return NUMBER.test(normalized.trim()) ? normalized : text;
}

export function isMultiValue(field: Pick<RunFormField, "type">): boolean {
  return MULTI_VALUE.has(field.type);
}

/** The field's label, or its technical name when it has none. */
export function fieldLabel(field: Pick<RunFormField, "label" | "name">): string {
  return field.label?.trim() || field.name;
}

/** The form fields in their display order (`order`, then as listed). */
export function orderedFields(contract: Pick<RunContract, "form_fields">): RunFormField[] {
  return (contract.form_fields ?? [])
    .map((field, index) => ({ field, index }))
    .sort(
      (a, b) => (a.field.order ?? a.index + 1) - (b.field.order ?? b.index + 1) || a.index - b.index
    )
    .map(({ field }) => field);
}

export function emptyValues(fields: readonly RunFormField[]): FormValues {
  return Object.fromEntries(
    fields.map((field) => [field.name, isMultiValue(field) ? [] : ""] as const)
  );
}

/** The runtime inputs in step order. */
export function orderedInputs(contract: Pick<RunContract, "steps_requiring_input">) {
  return [...(contract.steps_requiring_input ?? [])].sort((a, b) => a.step_order - b.step_order);
}

export type RunInputContract = Pick<
  RunContract,
  | "form_fields"
  | "steps_requiring_input"
  | "uses_flow_input"
  | "requires_text_input"
  | "requires_json_input"
  | "json_input"
>;

/** Only the published contract can tell us how to address a JSON value. */
export function structuredInputFor(contract: RunInputContract) {
  const spec = contract.json_input;
  if (
    !contract.requires_json_input ||
    !spec ||
    !Array.isArray(spec.keys) ||
    !spec.keys.length ||
    new Set(spec.keys).size !== spec.keys.length ||
    !spec.keys.every((key) => key === "json" || key === "structured") ||
    typeof spec.requires_text !== "boolean" ||
    (contract.requires_text_input === true && !spec.requires_text) ||
    contract.form_fields?.some(
      ({ name }) => spec.keys.some((key) => key === name) || (spec.requires_text && name === "text")
    ) ||
    !Number.isSafeInteger(spec.max_bytes) ||
    spec.max_bytes < 1
  )
    return null;
  return spec;
}

export type StructuredAnswers = Partial<Record<JsonInputKey, JsonValueInput>>;
export type StructuredDraft = Partial<Record<JsonInputKey, string>>;
export type StructuredErrors = Partial<
  Record<JsonInputKey, ReturnType<typeof parseStructuredInput>["problem"] | "missingValue">
>;

/** Validate on review, not on each keystroke. Never merge user-supplied keys into the envelope. */
export function checkStructuredInput(
  spec: NonNullable<RunInputContract["json_input"]>,
  draft: StructuredDraft
) {
  const answers: StructuredAnswers = {};
  const errors: StructuredErrors = {};
  for (const key of spec.keys) {
    const result = parseStructuredInput(draft[key] ?? "");
    if (result.problem) errors[key] = result.problem;
    else answers[key] = result.value;
  }
  return Object.keys(errors).length ? { errors } : { answers, errors };
}

/** Older contracts omit the input flags and still accept free text. */
export function takesFreeText(contract: RunInputContract): boolean {
  if (contract.requires_json_input) return structuredInputFor(contract)?.requires_text === true;
  if (contract.requires_text_input) return true;
  return (
    contract.uses_flow_input !== false &&
    (contract.form_fields ?? []).length === 0 &&
    (contract.steps_requiring_input ?? []).length === 0
  );
}

function multiValues(value: FieldValue | undefined): string[] {
  const list = Array.isArray(value) ? value : [];
  return list.map((item) => item.trim()).filter((item) => item.length > 0);
}

function singleValue(value: FieldValue | undefined): string {
  return typeof value === "string" ? value.trim() : "";
}

/** Whether the value can be sent for the field, and if not, why. */
export function fieldProblem(
  field: RunFormField,
  value: FieldValue | undefined
): FieldProblem | null {
  const options = field.options ?? [];
  if (isMultiValue(field)) {
    const values = multiValues(value);
    if (values.length === 0) return field.required ? "required" : null;
    if (field.type === "multiselect" && values.some((item) => !options.includes(item))) {
      return "option";
    }
    return null;
  }
  const text = singleValue(value);
  if (!text) return field.required ? "required" : null;
  if (field.type === "number") {
    const number = Number(text);
    if (!NUMBER.test(text) || !Number.isFinite(number)) return "number";
    if (!preservesDecimal(text, number)) return "range";
  }
  if (field.type === "date" && !calendarDate(text)) return "date";
  if (field.type === "select" && !options.includes(text)) return "option";
  return null;
}

/** Every field that cannot be sent as it is, by field name. */
export function fieldProblems(
  fields: readonly RunFormField[],
  values: FormValues,
  speakerCountField?: string | null
): Record<string, FieldProblem> {
  const problems: Record<string, FieldProblem> = Object.create(null);
  for (const field of fields) {
    const value = formEntry(values, field.name);
    const problem = fieldProblem(field, value);
    if (problem) {
      problems[field.name] = problem;
    } else if (field.name === speakerCountField && singleValue(value)) {
      const count = Number(value);
      if (!Number.isSafeInteger(count) || count < 1) problems[field.name] = "speakerCount";
    }
  }
  return problems;
}

/** Shared by the preview and request. Keep number drafts as text until validation. */
export function runFieldValue(field: RunFormField, value: FieldValue | undefined): FieldValue {
  if (isMultiValue(field)) {
    const items = multiValues(value);
    return field.type === "list" ? [...new Set(items)] : items;
  }
  if (field.type === "text") return typeof value === "string" ? value : "";
  return singleValue(value);
}

function payloadValue(field: RunFormField, value: FieldValue | undefined): unknown {
  const answer = runFieldValue(field, value);
  if (Array.isArray(answer) || field.type === "text") return answer;
  if (!answer) return null;
  return field.type === "number" ? Number(answer) : answer;
}

/** Only include keys declared by this publication. JSON stays nested under its own key. */
export function inputPayload(
  contract: RunInputContract,
  values: FormValues,
  freeText: string,
  structured?: StructuredAnswers
): Record<string, unknown> {
  const payload: Record<string, unknown> = Object.fromEntries(
    orderedFields(contract).map((field) => [
      field.name,
      payloadValue(field, formEntry(values, field.name))
    ])
  );
  if (takesFreeText(contract)) payload.text = freeText;
  for (const key of structuredInputFor(contract)?.keys ?? []) {
    if (structured?.[key] !== undefined) payload[key] = structured[key];
  }
  return payload;
}

function doneFiles(uploads: readonly UploadEntry[] | undefined): string[] {
  return (uploads ?? []).flatMap((entry) =>
    entry.state === "done" && entry.fileId ? [entry.fileId] : []
  );
}

/** The keys of a step's stored files, in order. */
export function doneKeys(uploads: readonly UploadEntry[] | undefined): string[] {
  return (uploads ?? []).flatMap((entry) =>
    entry.state === "done" && entry.fileId ? [entry.key] : []
  );
}

/** A reused file counts once per step. File type alone cannot tell us which files contributed. */
export function budgetFileKeys(
  inputs: readonly RuntimeInput[],
  uploads: UploadsByStep,
  countedFileIds?: ReadonlySet<string>
): string[] {
  if (!countedFileIds?.size) return [];
  return inputs.flatMap(({ step_id }) =>
    doneKeys(uploads[step_id]?.filter((entry) => entry.fileId && countedFileIds.has(entry.fileId)))
  );
}

/**
 * Whether a step's stored files are the parts of one recording made in the
 * form: more than one, every one recorded, all in the same recording.
 */
export function recordedAsOne(uploads: readonly UploadEntry[] | undefined): boolean {
  const done = (uploads ?? []).filter((entry) => entry.state === "done" && entry.fileId);
  const [first, ...rest] = done.map((entry) => entry.recording?.sessionId);
  return first !== undefined && rest.length > 0 && rest.every((session) => session === first);
}

/**
 * The live transcript kept with a recording continued after a reload, when
 * the step's stored files are every part it stands for, in recording order.
 */
function keptLiveTranscript(uploads: readonly UploadEntry[] | undefined): string | undefined {
  const parts = (uploads ?? []).filter((entry) => entry.state === "done" && entry.fileId);
  const kept = parts[0]?.recording?.liveTranscript;
  if (!kept || kept.parts !== parts.length) return;
  const same = parts.every(
    (entry, at) =>
      entry.recording?.liveTranscript?.id === kept.id &&
      (at === 0 || entry.recording.index > parts[at - 1]!.recording!.index)
  );
  return same ? kept.id : undefined;
}

/** Reordering a step is harmless. Repurposing it requires a new file choice. */
export function matchesUpload(
  entry: Pick<UploadEntry, "selectedFor" | "size">,
  input: RuntimeInput
) {
  const prior = entry.selectedFor;
  return (
    !prior ||
    prior === input ||
    (prior.step_id === input.step_id &&
      prior.input_format === input.input_format &&
      prior.label === input.label &&
      prior.description === input.description &&
      prior.max_duration_seconds === input.max_duration_seconds &&
      prior.max_recording_seconds === input.max_recording_seconds &&
      (input.max_file_size_bytes == null || entry.size <= input.max_file_size_bytes) &&
      (prior.accepted_mimetypes ?? []).join() === (input.accepted_mimetypes ?? []).join())
  );
}

/** The same document can be optional evidence in one step and essential in another. */
export function documentTextIssue(
  input: RuntimeInput,
  entry: Pick<UploadEntry, "state" | "hasText" | "refused">
) {
  if (entry.hasText !== false || input.input_format === "audio") return null;
  if (entry.refused) return "error";
  if (entry.state !== "done") return null;
  if (input.requires_text_per_document) return "error";
  return input.input_format === "document" ? "warning" : null;
}

/** Whether a step's files can be sent, and if not, why. */
export function inputProblem(
  input: RuntimeInput,
  uploads: readonly UploadEntry[] | undefined
): InputProblem | null {
  const entries = uploads ?? [];
  if (entries.some((entry) => !matchesUpload(entry, input))) return "changed";
  if (entries.some((entry) => entry.state === "checking")) return "checking";
  if (entries.some((entry) => entry.state === "uploading")) return "uploading";
  if (entries.some((entry) => entry.state === "failed" && !entry.refused)) return "failed";
  if (entries.some((entry) => documentTextIssue(input, entry) === "error")) return "document_text";
  if (entries.some((entry) => entry.refused)) return "refused";
  const count = doneFiles(entries).length;
  if (input.max_files != null && count > input.max_files) return "too_many";
  if (input.required && count === 0) return "required";
  return null;
}

/** Every step whose files cannot be sent as they are, by step id. */
export function inputProblems(
  contract: Pick<RunContract, "steps_requiring_input">,
  uploads: UploadsByStep
): Record<string, InputProblem> {
  const problems: Record<string, InputProblem> = {};
  for (const input of orderedInputs(contract)) {
    const problem = inputProblem(input, uploads[input.step_id]);
    if (problem) problems[input.step_id] = problem;
  }
  return problems;
}

/** More files in all than the flow takes (`aggregate_max_files`; null is unbounded). */
export function exceedsAggregate(
  contract: Pick<RunContract, "aggregate_max_files" | "steps_requiring_input">,
  uploads: UploadsByStep
): boolean {
  const limit = contract.aggregate_max_files;
  if (limit == null) return false;
  // Count the same steps as runRequest, even when a previous version took more files.
  const total = (contract.steps_requiring_input ?? []).reduce(
    (sum, input) => sum + doneFiles(uploads[input.step_id]).length,
    0
  );
  return total > limit;
}

/** Published templates that keep the flow from running until someone fixes them. */
export function blockingTemplates(contract: Pick<RunContract, "template_readiness">) {
  return (contract.template_readiness ?? []).filter(
    (item) => item.status === "needs_action" || item.status === "unavailable"
  );
}

/**
 * The flow needs speaker labels it cannot get: recording or uploading would
 * only end in `typed_io_speaker_service_unavailable`.
 */
export function speakersBlockRun(contract: Pick<RunContract, "transcription">): boolean {
  const labels = contract.transcription?.speaker_labels;
  return Boolean(labels?.required && labels.unavailable_reason);
}

/** Whether this run will label speakers, from the flow's rule and the person's choice. */
export function labelsSpeakers(
  contract: Pick<RunContract, "transcription">,
  choice: boolean | null
): boolean {
  const labels = contract.transcription?.speaker_labels;
  if (!labels) return false;
  if (labels.required) return true;
  if (labels.selectable && choice !== null) return choice;
  return labels.default;
}

/** The speaker count a run may bound: offered when speakers are labelled and the form has no count field. */
export function offersMaxSpeakers(
  contract: Pick<RunContract, "transcription">,
  speakerChoice: boolean | null
): boolean {
  const option = contract.transcription?.max_speakers;
  return Boolean(option && !option.form_field && labelsSpeakers(contract, speakerChoice));
}

/** Whether a step's files may be marked as the parts of one recording. */
export function offersSingleRecording(
  contract: Pick<RunContract, "transcription">,
  input: Pick<RuntimeInput, "input_format">,
  uploads: readonly UploadEntry[] | undefined
): boolean {
  return (
    contract.transcription?.single_recording === true &&
    input.input_format === "audio" &&
    uploads !== undefined &&
    uploads.length > 1 &&
    uploads.every((entry) => entry.state === "done" && entry.fileId) &&
    // A recording made in the form is sent as one without asking.
    !recordedAsOne(uploads)
  );
}

export type RunChoices = {
  structured?: StructuredAnswers;
  values: FormValues;
  freeText: string;
  uploads: UploadsByStep;
  /** Steps whose files the person marked as parts of one recording. */
  singleRecording: ReadonlySet<string>;
  /** The person's speaker-label choice, or null for the flow's default. */
  speakerLabels: boolean | null;
  /** The person's speaker bound, or null to leave it to the form or the flow. */
  maxSpeakers: number | null;
};

/** The request that starts the run, pinned to the contract's published version. */
export function runRequest(contract: RunContract, choices: RunChoices): RunCreateRequest {
  const stepInputs = Object.fromEntries(
    orderedInputs(contract).flatMap((input) => {
      const fileIds = doneFiles(choices.uploads[input.step_id]);
      if (fileIds.length === 0) return [];
      const uploads = choices.uploads[input.step_id];
      const single =
        (choices.singleRecording.has(input.step_id) &&
          offersSingleRecording(contract, input, uploads)) ||
        (contract.transcription?.single_recording === true &&
          input.input_format === "audio" &&
          recordedAsOne(uploads));
      // Streamed audio asks for its live text: the run uses it, or says why it could not.
      const streamed = (uploads ?? []).some(
        (entry) => entry.state === "done" && entry.fileId && entry.recording?.streamed
      );
      // Several parts go with the transcript only as one recording.
      const liveTranscript =
        streamed && (fileIds.length === 1 || single) ? keptLiveTranscript(uploads) : undefined;
      return [
        [
          input.step_id,
          {
            file_ids: fileIds,
            ...(single ? { single_recording: true } : {}),
            ...(streamed ? { streamed: true } : {}),
            ...(liveTranscript ? { live_transcript_id: liveTranscript } : {})
          }
        ]
      ];
    })
  );
  const labels = contract.transcription?.speaker_labels;
  return {
    expected_flow_version: contract.published_flow_version,
    input_payload_json: inputPayload(
      contract,
      choices.values,
      choices.freeText,
      choices.structured
    ),
    ...(Object.keys(stepInputs).length > 0 ? { step_inputs: stepInputs } : {}),
    ...(labels?.selectable && choices.speakerLabels !== null
      ? { speaker_labels: choices.speakerLabels }
      : {}),
    ...(choices.maxSpeakers !== null && offersMaxSpeakers(contract, choices.speakerLabels)
      ? { max_speakers: choices.maxSpeakers }
      : {})
  };
}

/** A recorder may finish after review. Only enrich the already reviewed recording. */
export function withLiveTranscripts(
  request: RunCreateRequest,
  transcripts: Readonly<Record<string, string>>
): RunCreateRequest {
  if (!request.step_inputs || !Object.keys(transcripts).length) return request;
  const inputs = { ...request.step_inputs };
  for (const [step, id] of Object.entries(transcripts)) {
    const input = inputs[step];
    if (input?.streamed && (input.file_ids?.length === 1 || input.single_recording)) {
      inputs[step] = { ...input, live_transcript_id: id };
    }
  }
  return { ...request, step_inputs: inputs };
}

/** Where a refusal of the run belongs: at a form field, at a step's files, or above the form. */
export type RefusalTarget =
  { kind: "field"; name: string } | { kind: "input"; stepId: string } | { kind: "form" };

/**
 * The fields a refusal of the run names in its `context`: `field_name` for a
 * form value, `step_id` or `step_ids` for a step's files. A refusal that
 * names nothing on the form, or names something the form does not have,
 * belongs above it.
 */
export function refusalTargets(
  error: unknown,
  contract: Pick<RunContract, "form_fields" | "steps_requiring_input">
): RefusalTarget[] {
  const context = error instanceof EneoApiError ? (error.context ?? {}) : {};
  const fieldName = context.field_name;
  if (
    typeof fieldName === "string" &&
    (contract.form_fields ?? []).some((field) => field.name === fieldName)
  ) {
    return [{ kind: "field", name: fieldName }];
  }
  const inputIds = new Set((contract.steps_requiring_input ?? []).map((input) => input.step_id));
  const stepIds = [
    ...(typeof context.step_id === "string" ? [context.step_id] : []),
    ...(Array.isArray(context.step_ids)
      ? context.step_ids.filter((id): id is string => typeof id === "string")
      : [])
  ].filter((id) => inputIds.has(id));
  if (stepIds.length > 0) return stepIds.map((stepId) => ({ kind: "input", stepId }));
  return [{ kind: "form" }];
}
