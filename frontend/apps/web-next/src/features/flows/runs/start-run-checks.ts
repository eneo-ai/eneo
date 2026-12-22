import {
  documentTextIssue,
  isMultiValue,
  fieldLabel,
  fieldProblems,
  formEntry,
  labelsSpeakers,
  runFieldValue,
  runRequest,
  type RunChoices,
  type RunInputContract,
  type StructuredAnswers,
  orderedFields,
  orderedInputs,
  takesFreeText,
  type FieldValue,
  type FormValues
} from "./run-contract";
import type { RunContract, RunCreateRequest, RunFormField, RuntimeInput } from "./runs-api";

/**
 * Pure rules for the start dialog's extras: the run's own name, the form as a
 * previous run filled it, and the summary shown before the run starts.
 */

/** The most characters a run's name may have, as the core counts them (code points). */
export const RUN_LABEL_MAX_LENGTH = 120;

/**
 * The name as the core takes it: one line (line breaks and control
 * characters become spaces) of at most `RUN_LABEL_MAX_LENGTH` characters.
 * `cut` says whether characters past the limit were left out.
 */
export function fitRunLabel(text: string): { label: string; cut: boolean } {
  const oneLine = text.replace(/[\p{Cc}\u2028\u2029]+/gu, " ");
  const characters = Array.from(oneLine);
  if (characters.length <= RUN_LABEL_MAX_LENGTH) return { label: oneLine, cut: false };
  return { label: characters.slice(0, RUN_LABEL_MAX_LENGTH).join(""), cut: true };
}

/** The start request with the run's name, trimmed; a blank name is left out. */
export function withRunLabel(body: RunCreateRequest, label: string): RunCreateRequest {
  const trimmed = label.trim();
  return trimmed ? { ...body, run_label: trimmed } : body;
}

/** A value a previous run sent, as the form field holds it now. */
function reusedValue(field: RunFormField, value: unknown): FieldValue {
  const scalar = (item: unknown) =>
    typeof item === "string" || typeof item === "number" || typeof item === "boolean";
  if (isMultiValue(field)) {
    if (Array.isArray(value)) return value.every(scalar) ? value.map(String) : [];
    if (field.type === "multiselect" && typeof value === "string" && field.options?.includes(value))
      return [value];
    return typeof value === "string"
      ? value
          .split(",")
          .map((item) => item.trim())
          .filter((item) => item.length > 0)
      : [];
  }
  return scalar(value) ? String(value) : "";
}

/**
 * The form as a previous run filled it, from that run's accepted input
 * (`input_payload_json`): every field the form has now gets the value the run
 * sent for it (a list for a multi-value field) or is left empty, and a
 * free-text form gets the run's text or null when the run sent none.
 * Files are never copied from a previous run.
 */
export function reusedInput(
  contract: RunInputContract,
  payload: Record<string, unknown> | null | undefined
): { values: FormValues; freeText: string | null } {
  const previous = payload ?? {};
  const values = Object.fromEntries(
    orderedFields(contract).map(
      (field) => [field.name, reusedValue(field, formEntry(previous, field.name))] as const
    )
  );
  const text = previous.text;
  return {
    values,
    freeText: takesFreeText(contract) && typeof text === "string" ? text : null
  };
}

type AnswerChange =
  | { field: RunFormField; current: FieldValue | undefined; value: FieldValue }
  | { field: null; current: string | undefined; value: string };

function answerForComparison(field: RunFormField, value: FieldValue | undefined) {
  const answer = runFieldValue(field, value);
  if (Array.isArray(answer)) return answer.length ? answer : undefined;
  return answer.trim() ? answer : undefined;
}

/**
 * Replace the set of answers, never silently merge two cases. Only offer clears
 * alongside a new answer, and never write an option the control cannot show.
 * Run detail has no historical field definitions, so these labels are today's.
 */
export function reuseProposal(
  contract: RunInputContract,
  payload: Record<string, unknown> | null | undefined,
  values: FormValues,
  freeText: string,
  speakerCountField?: string | null
) {
  const previous = reusedInput(contract, payload);
  const fields = orderedFields(contract);
  const problems = fieldProblems(fields, previous.values, speakerCountField);
  const changes: AnswerChange[] = [];
  const unmatched = new Set(
    Object.keys(payload ?? {}).filter((key) => {
      const raw = payload?.[key];
      return raw != null && raw !== "" && (!Array.isArray(raw) || raw.length > 0);
    })
  );
  for (const field of fields) {
    const current = answerForComparison(field, formEntry(values, field.name));
    const answer = problems[field.name]
      ? undefined
      : answerForComparison(field, formEntry(previous.values, field.name));
    if (answer !== undefined) unmatched.delete(field.name);
    if (JSON.stringify(answer) !== JSON.stringify(current)) {
      changes.push({ field, current, value: answer ?? (isMultiValue(field) ? [] : "") });
    }
  }
  if (takesFreeText(contract)) {
    if (previous.freeText !== null) unmatched.delete("text");
    const value = previous.freeText?.trim() ? previous.freeText : "";
    const current = freeText.trim() ? freeText : undefined;
    if ((current ?? "") !== value) changes.push({ field: null, current, value });
  }
  const offered = changes.some(({ value }) => value.length > 0) ? changes : [];
  return {
    changes: offered,
    replaces: offered.some(({ current }) => current !== undefined),
    skipped: unmatched.size > 0
  };
}

/** Whether the form has anything a previous run's input could fill: fields, or a free text. */
export function takesReusableInput(contract: RunInputContract): boolean {
  return (
    !contract.requires_json_input &&
    ((contract.form_fields ?? []).length > 0 || takesFreeText(contract))
  );
}

/**
 * Whether the run's files (or recording) lead the start form: some are required and every field
 * is optional, so the fields follow as extras. The form and its summary keep this order.
 */
export function inputsComeFirst(
  inputs: readonly Pick<RuntimeInput, "required">[],
  fields: readonly Pick<RunFormField, "required">[],
  otherRequired = false
): boolean {
  return (
    !otherRequired &&
    inputs.some((input) => input.required) &&
    fields.every((field) => !field.required)
  );
}

/** A field name alone is not enough to transfer an answer to another version. */
export function carryFormAnswers(
  previous: RunContract,
  next: RunContract | null,
  values: FormValues
) {
  const fields = new Map((next ? orderedFields(next) : []).map((field) => [field.name, field]));
  const kept: FormValues = Object.create(null);
  const withdrawn: { name: string; value: string }[] = [];
  for (const field of orderedFields(previous)) {
    const answer = formEntry(values, field.name);
    if (answer === undefined) continue;
    const target = fields.get(field.name);
    if (
      target &&
      target.type === field.type &&
      fieldLabel(target) === fieldLabel(field) &&
      target.role === field.role
    ) {
      // An option removed by republication can no longer be unchecked.
      // Keep available choices and show the rest with the other withdrawn answers.
      if (target.type === "multiselect" && Array.isArray(answer)) {
        const available = new Set(target.options);
        const removed = answer.filter((item) => !available.has(item));
        if (removed.length) withdrawn.push({ name: fieldLabel(field), value: removed.join("\n") });
        kept[field.name] = answer.filter((item) => available.has(item));
      } else if (
        target.type === "select" &&
        typeof answer === "string" &&
        answer &&
        !target.options?.includes(answer)
      ) {
        withdrawn.push({ name: fieldLabel(field), value: answer });
      } else {
        kept[field.name] = answer;
      }
    } else {
      const value = Array.isArray(answer) ? answer.join("\n") : answer;
      if (value.trim()) withdrawn.push({ name: fieldLabel(field), value });
    }
  }
  return { kept, withdrawn };
}

/** What the run is sent, as the summary before starting lists it. */
export type StartSummary = {
  structured?: StructuredAnswers;
  /** The run's name, or null when it has none. */
  runLabel: string | null;
  /** Preserve item boundaries, including commas in an individual choice. */
  fields: { field: RunFormField; value: FieldValue }[];
  /** The free text, or null when the form takes none or it is blank. */
  freeText: string | null;
  speakers?: { enabled: boolean; max?: number | null };
  multipleFileInputs: boolean;
  /** The stored files of each step that has any, in step order. */
  files: {
    input: RuntimeInput;
    singleRecording?: boolean;
    files: {
      key: string;
      name: string;
      size: number;
      sameFileAsStep?: number;
      missingText?: boolean;
    }[];
  }[];
};

/** Match settle_max_speakers without sending an inherited value as an override. */
function speakerLimit(contract: RunContract, request: RunCreateRequest) {
  // An explicit null requests automatic counting. Only an omitted limit inherits.
  if (request.max_speakers !== undefined) return request.max_speakers;
  const option = contract.transcription?.max_speakers;
  const answer = option?.form_field ? request.input_payload_json?.[option.form_field] : null;
  return typeof answer === "number" ? answer : option?.default;
}

/**
 * The summary before starting: the run's name, the fields given a value, the
 * free text and the files, as the start request will send them. Empty
 * optional fields are left out, as they carry no answer.
 */
export function startSummary(
  contract: RunContract,
  choices: RunChoices & { runLabel: string },
  request = runRequest(contract, choices)
): StartSummary {
  const payload = request.input_payload_json;
  const fields = orderedFields(contract).flatMap((field) => {
    const answer = payload && formEntry(payload, field.name);
    const value = Array.isArray(answer) ? answer.map(String) : String(answer ?? "");
    return value.length ? [{ field, value }] : [];
  });
  const freeText = takesFreeText(contract) && typeof payload?.text === "string" ? payload.text : "";
  const firstStep = new Map<string, number>();
  const inputs = orderedInputs(contract);
  const files = inputs.flatMap((input) => {
    const stored = (choices.uploads[input.step_id] ?? []).flatMap((entry) => {
      if (entry.state !== "done" || !entry.fileId) return [];
      const sameFileAsStep = firstStep.get(entry.fileId);
      if (sameFileAsStep === undefined) firstStep.set(entry.fileId, input.step_order);
      return [
        {
          key: entry.key,
          name: entry.name,
          size: entry.size,
          sameFileAsStep,
          missingText: !!documentTextIssue(input, entry)
        }
      ];
    });
    const singleRecording = request.step_inputs?.[input.step_id]?.single_recording === true;
    return stored.length > 0 ? [{ input, files: stored, singleRecording }] : [];
  });
  const enabled = labelsSpeakers(contract, choices.speakerLabels);
  return {
    structured: choices.structured,
    runLabel: choices.runLabel.trim() || null,
    multipleFileInputs: inputs.length > 1 || !!choices.structured || !!contract.requires_text_input,
    speakers:
      contract.transcription?.speaker_labels &&
      files.some((group) => group.input.input_format === "audio")
        ? { enabled, max: enabled ? speakerLimit(contract, request) : undefined }
        : undefined,
    fields,
    freeText: freeText || null,
    files
  };
}

/** Whether the summary has nothing to list. */
export function summaryIsEmpty(summary: StartSummary): boolean {
  return (
    !summary.structured &&
    summary.runLabel === null &&
    summary.fields.length === 0 &&
    summary.freeText === null &&
    summary.files.length === 0
  );
}
