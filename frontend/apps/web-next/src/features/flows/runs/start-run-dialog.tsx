import { AlertDialog } from "@/components/astryx/alert-dialog";
import { Banner } from "@astryxdesign/core/Banner";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@/components/astryx/dialog";
import { LayoutFooter } from "@astryxdesign/core/Layout";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useAnnounce, useMediaQuery } from "@astryxdesign/core/hooks";
import { onlineManager, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useFormatter, useLocale, useTranslations } from "use-intl";
import {
  Fragment,
  useCallback,
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type Ref
} from "react";
import { flushSync } from "react-dom";
import { useAppContext } from "@/components/providers/app-context";
import { blockingError, ListError, RefreshError } from "@/components/composites/query-state";
import { LoadingState } from "@/components/composites/loading-state";
import { EneoApiError, errorReferenceLines } from "@/lib/api/errors";
import { PHONE_QUERY, usePhoneScreen } from "@/lib/hooks/use-media-match";
import { useOnline } from "@/lib/hooks/use-online";
import { formatBytes } from "@/lib/format";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { formFieldsOf, restrictedBeforeApproval } from "../flow-form-fields";
import { NOT_PUBLISHED } from "../flow-refusals";
import type { FlowPublic } from "../flows-api";
import { structuredAnchor, StructuredRunField } from "./structured-run-fields";
import { exceedsInlineLimit, MAX_JSON_SOURCE_BYTES, type JsonInputKey } from "./structured-input";
import { JsonInputGuidance } from "./json-input-guidance";
import { RecordingKeeper } from "./recording/recording-keeper";
import { RunRecorder, type RecorderHandle } from "./recording/run-recorder";
import {
  blockingTemplates,
  budgetFileKeys,
  checkStructuredInput,
  structuredInputFor,
  type StructuredAnswers,
  type StructuredDraft,
  type StructuredErrors,
  doneKeys,
  exceedsAggregate,
  excludedRecordingParts,
  fieldLabel,
  fieldProblems,
  formEntry,
  inputProblems,
  labelsSpeakers,
  offersMaxSpeakers,
  offersSingleRecording,
  orderedFields,
  orderedInputs,
  refusalTargets,
  runRequest,
  withLiveTranscripts,
  speakersBlockRun,
  takesFreeText,
  type FieldValue,
  type UploadsByStep,
  type FormValues
} from "./run-contract";
import {
  ExcludedRecordings,
  focusDocumentProblem,
  inputAnchorId,
  inputFileAnchorId,
  inputProblemText,
  RunFileInput
} from "./run-file-inputs";
import {
  fieldAnchorId,
  fieldProblemText,
  focusFirstControl,
  RunFormFieldControl
} from "./run-form-fields";
import { flowErrorText, type InputLimit, inputSizeRefusal, refusalText } from "./run-messages";
import {
  checkRunJson,
  newIdempotencyKey,
  runContractQueryOptions,
  runKeys,
  startRun,
  type RunContract,
  type RunCreateRequest,
  type RunFormField,
  type RunJsonCheckResult,
  type RunPublic,
  type RuntimeInput
} from "./runs-api";
import {
  carryFormAnswers,
  inputsComeFirst,
  startSummary,
  summaryIsEmpty,
  withRunLabel,
  type StartSummary
} from "./start-run-checks";
import {
  RunDialogLayout,
  RunFormAction,
  RunLabelField,
  useLastInput,
  type AnswerPreview
} from "./start-run-extras";
import { RunInputDetails, StartRunSummary } from "./start-run-summary";
import { reusableFiles, useRuntimeUploads } from "./use-runtime-uploads";

type ServerProblems = {
  fields: Record<string, string>;
  inputs: Record<string, string>;
};

const NO_SERVER_PROBLEMS: ServerProblems = { fields: {}, inputs: {} };

/** What the dialog asks of its form. */
type StartRunFormHandle = {
  /** A recording runs, or recorded parts would be thrown away with the form. */
  holdsRecording: () => boolean;
  cancelReuse: () => void;
  confirmReuse: () => void;
  /** Something is filled in or uploaded that closing the form would throw away. */
  holdsInput: () => boolean;
  /** The form's recordings are thrown away, from this device too. */
  discardRecordings: () => void;
  /** Moves focus to the form's first control, after going back from the summary. */
  focusForm: () => void;
};

function without(record: Record<string, string>, keys: string[]): Record<string, string> {
  const remaining = { ...record };
  for (const key of keys) delete remaining[key];
  return remaining;
}

/** Whether the flow reads anything given at the start: one fed by an API or a tool may not. */
function takesInput(flow: FlowPublic, contract: RunContract): boolean {
  return (
    !!contract.form_fields?.length ||
    !!contract.steps_requiring_input?.length ||
    (contract.uses_flow_input ?? flow.steps.some((step) => step.input_source === "flow_input"))
  );
}

function formNamesRun(flow: FlowPublic, contract: RunContract): boolean {
  const fields = contract.form_fields ?? [];
  if (fields.some((field) => field.role === "run_label")) return true;
  // Older servers omit roles. Only trust metadata for a matching, still-published field.
  if (!fields.some((field) => field.role === undefined)) return false;
  const legacy = formFieldsOf(flow.metadata_json).find((field) => field.role === "run_label");
  return fields.some(
    (field) => field.role === undefined && field.name === legacy?.name && field.type === legacy.type
  );
}

/** The notices that keep the flow from running, or that the person should know first. */
function ContractNotices({
  flow,
  contract,
  toolNoticeId
}: {
  flow: FlowPublic;
  contract: RunContract;
  toolNoticeId?: string;
}) {
  const t = useTranslations();
  const format = useFormatter();
  const toolSteps = contract.tool_step_orders;
  const classification = contract.security_classification;
  const labels = contract.transcription?.speaker_labels;
  const templates = blockingTemplates(contract);
  return (
    <>
      {classification ? (
        <Banner
          status="info"
          title={t("flow_runs_classification_title", { name: classification.name })}
          description={classification.description?.trim() || undefined}
          collapsible={false}
        />
      ) : null}
      {contract.whole_input_in_request && (
        <Banner
          status="warning"
          title={t("flow_runs_whole_request_title")}
          description={t("flow_runs_whole_request_detail")}
          collapsible={false}
        />
      )}
      {toolSteps == null ? (
        <Banner
          id={toolNoticeId}
          status="warning"
          title={t("flow_runs_tool_steps_unknown")}
          collapsible={false}
        />
      ) : toolSteps.length > 0 ? (
        <Banner
          id={toolNoticeId}
          status="info"
          title={t("flow_runs_fixed_tool_title", { steps: format.list(toolSteps.map(String)) })}
          description={t("flow_runs_fixed_tool_info")}
          collapsible={false}
        />
      ) : null}
      {restrictedBeforeApproval(flow.metadata_json) ? (
        <Banner
          status="warning"
          title={t("flow_runs_sensitive_title")}
          description={t("flow_runs_sensitive_body")}
          collapsible={false}
        />
      ) : null}
      {templates.length > 0 ? (
        <Banner
          status="error"
          title={t("flow_runs_template_blocked_title")}
          // Each template that blocks the run, by name, with what to do about it.
          description={templates
            .map((item) => {
              const name = item.template_name?.trim();
              const reason = flowErrorText(item.message_code, t);
              if (reason) {
                return name
                  ? t("flow_runs_template_blocked_named_reason", { name, reason })
                  : reason;
              }
              return name
                ? t("flow_runs_template_blocked_named", { name })
                : t("flow_runs_template_blocked");
            })
            .join(" ")}
          collapsible={false}
        />
      ) : null}
      {labels?.unavailable_reason ? (
        <Banner
          status={labels.required ? "error" : "warning"}
          title={
            labels.required
              ? t("flow_runs_speakers_blocked_title")
              : t("flow_runs_speakers_skipped_title")
          }
          description={
            labels.unavailable_reason === "not_chosen"
              ? t("flow_runs_speakers_not_chosen")
              : t("flow_runs_speakers_picked_unavailable")
          }
          collapsible={false}
        />
      ) : null}
    </>
  );
}

type Review = {
  contract: RunContract;
  request: RunCreateRequest;
  uploads: UploadsByStep;
  summary: StartSummary;
  checkUnavailable: boolean;
  startInterrupted?: boolean;
  /** Null unless the browser could not confirm a local copy of omitted audio. */
  audioLossAccepted: boolean | null;
};

function StartRunForm({
  flow,
  contract,
  contractCurrent,
  formId,
  summaryHeading,
  toolNoticeId,
  reviewed,
  onReview,
  preview,
  onPreview,
  online,
  checkingJson,
  onCheckJson,
  onPendingChange,
  onStarted,
  onSaveForLater,
  handleRef
}: {
  flow: FlowPublic;
  contract: RunContract;
  contractCurrent: boolean;
  formId: string;
  summaryHeading: Ref<HTMLHeadingElement>;
  toolNoticeId: string;
  /** The summary shows: the form is hidden, and sending it starts the run. */
  reviewed: Review | null;
  /** Shows the summary of what the form sends, or (null) the form again. */
  onReview: (summary: Review | null) => void;
  preview: AnswerPreview | null;
  onPreview: (preview: AnswerPreview | null) => void;
  online: boolean;
  checkingJson: boolean;
  onCheckJson: (version: number, answers: StructuredAnswers) => Promise<RunJsonCheckResult | null>;
  onPendingChange: (pending: boolean) => void;
  onStarted: (run: RunPublic) => void;
  /** Closes the form; its recordings stay on the device to continue later. */
  onSaveForLater: () => void;
  handleRef?: Ref<StartRunFormHandle>;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const summaryRef = useRef<HTMLDivElement>(null);
  const locale = useLocale();
  const format = useFormatter();
  const structured = structuredInputFor(contract);
  const apiOnly = !!contract.requires_json_input && !structured;
  useEffect(() => {
    if (apiOnly) {
      // A refresh can remove the focused action, error or step.
      if (document.activeElement === document.body) summaryRef.current?.focus();
    }
  }, [apiOnly, contract, contractCurrent, flow]);
  const lastRequest = useRef<{ body: string; key: string } | null>(null);
  const inputs = apiOnly ? [] : orderedInputs(contract);
  const { uploads, add, remove, retry, fileOf, claim, move, reuse, isCurrent, reserve, reserved } =
    useRuntimeUploads(flow.id, contract.runtime_upload_policy, inputs);
  // Each audio step's recorder, asked from the event handlers below.
  const recorders = useRef(new Map<string, RecorderHandle>());
  const [waitingForText, setWaitingForText] = useState(false);
  // The step whose recording ran when the person tried to start the run.
  const [stopFirst, setStopFirst] = useState<string | null>(null);
  // The form's recordings, kept on the device until the run takes them or they are thrown away.
  // Only the signed-in person's recordings are kept and offered: others may use this browser.
  const { user } = useAppContext();
  const [keeper] = useState(() => new RecordingKeeper(flow.id, user.id));
  const excludedParts = excludedRecordingParts(
    reviewed && !apiOnly ? orderedInputs(reviewed.contract) : inputs,
    uploads
  );

  function recorderRef(stepId: string) {
    return (handle: RecorderHandle | null) => {
      if (handle) recorders.current.set(stepId, handle);
      else recorders.current.delete(stepId);
    };
  }
  const [runLabel, setRunLabel] = useState("");
  const [values, setValues] = useState<FormValues>({});
  const [freeText, setFreeText] = useState("");
  const reading = useRef(new Set<string>());
  const trackRead = useCallback((name: string, active: boolean) => {
    if (active) reading.current.add(name);
    else reading.current.delete(name);
  }, []);
  const [jsonDraft, setJsonDraft] = useState<StructuredDraft>({});
  const [jsonErrors, setJsonErrors] = useState<StructuredErrors>({});
  // Keep failed replacements with their original drafts, even across a publication refresh.
  const [fileErrors, setFileErrors] = useState<Partial<Record<JsonInputKey, string>>>({});
  const [groupedFiles, setGroupedFiles] = useState<ReadonlyMap<string, ReadonlySet<string>>>(
    new Map()
  );
  // Order can change and a refused pick adds a row. Only the files that will be sent matter.
  const singleRecording = new Set<string>();
  for (const [stepId, group] of groupedFiles) {
    const keys = doneKeys(uploads[stepId]);
    if (keys.length === group.size && keys.every((key) => group.has(key))) {
      singleRecording.add(stepId);
    }
  }
  const [speakerLabels, setSpeakerLabels] = useState<boolean | null>(null);
  const [maxSpeakers, setMaxSpeakers] = useState<number | null>(null);
  const maxSpeakerOption = contract.transcription?.max_speakers;
  const speakerCountField = labelsSpeakers(contract, speakerLabels)
    ? maxSpeakerOption?.form_field
    : null;
  // Astryx keeps the last committed value while a rejected edit is visible.
  // Native date inputs can unmount without reporting that the rejected edit is gone.
  const [rejected, setRejected] = useState<ReadonlySet<string>>(() => new Set());
  const speakerAnchor = `${formId}-max-speakers`;
  const [submitted, setSubmitted] = useState(false);
  const [server, setServer] = useState<ServerProblems>(NO_SERVER_PROBLEMS);
  const [lastProblem, setFormProblem] = useState<{
    title: string;
    message: string;
    budget?: InputLimit["budget"];
    fileKeys?: string[];
  } | null>(null);
  // Adding a file cannot reduce the total. A replacement counts only once it succeeds.
  let formProblem = lastProblem;
  if (lastProblem?.fileKeys?.length) {
    const selected = new Set(inputs.flatMap((input) => doneKeys(uploads[input.step_id])));
    if (lastProblem.fileKeys.some((key) => !selected.has(key))) formProblem = null;
  }

  const {
    cancel: cancelReuse,
    onEdit: editInput,
    control: reuseControl,
    trigger: reuseTrigger,
    confirm: confirmReuse,
    comparison
  } = useLastInput({
    flowId: flow.id,
    contract,
    enabled: contractCurrent && !reviewed,
    preview,
    onPreview,
    hasRejectedEntry: rejected.size > 0,
    values,
    freeText,
    speakerCountField,
    hasName: !!runLabel.trim(),
    hasFiles: Object.values(uploads).some((entries) => entries.length > 0),
    recording: () => [...recorders.current.values()].some((recorder) => recorder.busy()),
    onApply: (changes) => {
      const fields: [string, FieldValue][] = [];
      for (const change of changes) {
        if (change.field) fields.push([change.field.name, change.value]);
        else changeFreeText(change.value);
      }
      if (fields.length) applyValues(Object.fromEntries(fields));
    }
  });
  const wasPreviewing = useRef(false);
  useLayoutEffect(() => {
    if (wasPreviewing.current && !preview && !apiOnly) {
      const trigger = reuseTrigger.current;
      if (!contractCurrent) focusFirstControl(`${formId}-refresh`);
      else if (trigger && !trigger.disabled) trigger.focus();
      else focusFirstControl(formId);
    }
    wasPreviewing.current = !!preview;
  }, [preview, contractCurrent, apiOnly, formId, reuseTrigger]);

  const reserveRecording = useCallback(
    (stepId: string, count: number) => {
      if (count) editInput();
      reserve(stepId, count);
      if (!count) setStopFirst((current) => (current === stepId ? null : current));
    },
    [reserve, editInput]
  );

  const fields = orderedFields(contract);
  const namedByForm = formNamesRun(flow, contract);
  const freeTextForm = takesFreeText(contract);
  const [lastForm, setLastForm] = useState(contract);
  const [retired, setRetired] = useState<{ name: string; value: string }[]>([]);
  const [updated, setUpdated] = useState(false);
  const updatedVersion =
    updated && !formProblem && !apiOnly && !reviewed ? contract.published_flow_version : null;
  useEffect(() => {
    if (updatedVersion != null) announce(t("flow_runs_version_changed"));
  }, [updatedVersion, announce, t]);
  if (rejected.size && (apiOnly || lastForm !== contract)) {
    // A new publication can reuse a date field's name for a different control.
    const active = new Set<string>();
    if (!apiOnly) {
      for (const field of fields) {
        if (field.type === "date") active.add(fieldAnchorId(formId, field.name));
      }
      if (offersMaxSpeakers(contract, speakerLabels)) active.add(speakerAnchor);
    }
    setRejected(new Set([...rejected].filter((id) => active.has(id))));
  }
  if (!apiOnly && lastForm !== contract) {
    setLastForm(contract);
    const { kept, withdrawn } = carryFormAnswers(lastForm, contract, values);
    setValues(kept);
    if (namedByForm && runLabel.trim()) {
      withdrawn.push({ name: t("flow_run_extras_run_label"), value: runLabel });
      setRunLabel("");
    }
    if (!freeTextForm && freeText.trim()) {
      withdrawn.push({ name: t("flow_runs_free_text"), value: freeText });
      setFreeText("");
    }
    const nextDraft: StructuredDraft = {};
    const nextFileErrors: Partial<Record<JsonInputKey, string>> = {};
    for (const name of ["json", "structured"] as const) {
      const value = jsonDraft[name];
      if (!value) continue;
      if (structured?.keys.includes(name)) {
        nextDraft[name] = value;
        nextFileErrors[name] = fileErrors[name];
      } else withdrawn.push({ name, value });
    }
    setJsonDraft(nextDraft);
    setFileErrors(nextFileErrors);
    setJsonErrors({});
    setServer(NO_SERVER_PROBLEMS);
    if (withdrawn.length) setRetired([...retired, ...withdrawn]);
    if (lastForm.published_flow_version !== contract.published_flow_version) {
      if (lastProblem?.budget) setFormProblem(null);
      setUpdated(true);
    }
  }
  const labels = contract.transcription?.speaker_labels;
  const blocked = blockingTemplates(contract).length > 0 || speakersBlockRun(contract);
  // In reading and Tab order alike.
  const mixed = !!structured || !!contract.requires_text_input;
  const showFileStep = inputs.length > 1 || mixed;
  const inputsFirst = inputsComeFirst(inputs, fields, mixed);

  // A step reads the free text: a run without it has nothing to work with.
  const freeTextNeeded = freeTextForm && (mixed || takesInput(flow, contract));
  const requirements = new Set<string>();
  if (fields.some((field) => field.required)) requirements.add(t("flow_runs_need_fields"));
  if (structured) requirements.add(t("flow_runs_need_json"));
  if (freeTextNeeded) requirements.add(t("flow_runs_need_text"));
  for (const input of inputs) {
    if (input.required) requirements.add(t(`flow_runs_need_${input.input_format}`));
  }
  const freeTextAnchor = `${formId}-free-text`;
  const freeTextMissing = submitted && freeTextNeeded && !freeText.trim();
  const invalidSpeakerLimit =
    maxSpeakers != null && (!Number.isSafeInteger(maxSpeakers) || maxSpeakers < 1);
  const speakerError = rejected.has(speakerAnchor) || invalidSpeakerLimit;
  const fieldIssues = submitted ? fieldProblems(fields, values, speakerCountField) : null;
  const inputIssues = inputProblems(contract, uploads);
  const tooManyInAll = submitted && exceedsAggregate(contract, uploads);

  function reportEntry(id: string, invalid: boolean) {
    if (invalid) editInput();
    setRejected((current) => {
      if (current.has(id) === invalid) return current;
      const next = new Set(current);
      if (invalid) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  function fieldMessage(field: RunFormField): string | null {
    if (rejected.has(fieldAnchorId(formId, field.name))) {
      return field.type === "date" ? fieldProblemText(field, "date", t) : null;
    }
    const issue = fieldIssues?.[field.name];
    return issue
      ? fieldProblemText(field, issue, t)
      : (formEntry(server.fields, field.name) ?? null);
  }

  function fileFeedback(input: RuntimeInput) {
    const stepId = input.step_id;
    if (stopFirst === stepId) return { message: t("flow_transcript_rec_stop_first") };
    const issue = inputIssues[stepId];
    if (!issue || (!submitted && issue !== "document_text"))
      return { message: server.inputs[stepId] ?? null };
    const message = inputProblemText(input, issue, t, showFileStep, uploads[stepId]);
    return issue === "checking" || issue === "uploading"
      ? { message: null, waitMessage: message }
      : { message };
  }

  function focusFileField(stepId: string) {
    const anchor = inputFileAnchorId(formId, stepId);
    if (focusFirstControl(anchor)) {
      document.getElementById(anchor)?.scrollIntoView?.({ block: "nearest" });
    }
  }

  function clearAnswerLimit() {
    if (formProblem?.budget === "answers" || formProblem?.budget === "inline_text")
      setFormProblem(null);
  }

  function changeFreeText(value: string) {
    clearAnswerLimit();
    setFreeText(value);
  }

  function applyValues(changes: FormValues) {
    clearAnswerLimit();
    setValues((current) => ({ ...current, ...changes }));
    const keys = Object.keys(changes);
    if (keys.some((name) => formEntry(server.fields, name))) {
      setServer((current) => ({ ...current, fields: without(current.fields, keys) }));
    }
  }

  function clearInputProblem(input: RuntimeInput) {
    editInput();
    const stepId = input.step_id;
    if (!server.inputs[stepId]) return;
    setServer((current) => ({ ...current, inputs: without(current.inputs, [stepId]) }));
  }

  function showFormProblem(
    message: string,
    title = t("flow_runs_not_started"),
    limit?: InputLimit
  ) {
    const fileKeys = budgetFileKeys(inputs, uploads, limit?.countedFileIds);
    flushSync(() => setFormProblem({ title, message, budget: limit?.budget, fileKeys }));
    summaryRef.current?.focus();
  }

  useImperativeHandle(handleRef, () => ({
    cancelReuse,
    confirmReuse: () => confirmReuse?.(),
    holdsRecording: () =>
      [...recorders.current.values()].some((recorder) => recorder.busy()) ||
      Object.values(uploads).some((entries) => entries.some((entry) => entry.recording)),
    holdsInput: () =>
      rejected.size > 0 ||
      retired.length > 0 ||
      Object.values(values).some((value) =>
        Array.isArray(value) ? value.some((item) => item.trim()) : value.trim() !== ""
      ) ||
      freeText.trim() !== "" ||
      Object.values(jsonDraft).some((value) => value.trim() !== "") ||
      runLabel.trim() !== "" ||
      Object.values(uploads).some((entries) => entries.length > 0),
    discardRecordings: () => void keeper.forgetAll(),
    focusForm: () => void focusFirstControl(formId)
  }));

  function send(body: RunCreateRequest) {
    // A retried request with the same body keeps its key, so a lost
    // response cannot start the run twice; a changed body is a new run.
    const serialized = JSON.stringify(body);
    const key =
      lastRequest.current?.body === serialized ? lastRequest.current.key : newIdempotencyKey();
    lastRequest.current = { body: serialized, key };
    return startRun(flow.id, body, key);
  }

  function focusJson(key: "json" | "structured") {
    const id = structuredAnchor(formId, key);
    focusFirstControl(id);
    // Keep the explanation below the field above the sticky actions.
    document.getElementById(id)?.scrollIntoView?.({ block: "nearest" });
  }

  function showJsonProblem(error: EneoApiError) {
    if (!structured) return false;
    if (error.reason === "flow_run_input_payload_too_large") {
      showFormProblem(
        t("flow_runs_json_error_large", { limit: formatBytes(structured.max_bytes, locale) }),
        t("flow_runs_input_too_large"),
        { budget: "answers" }
      );
      return true;
    }
    const key = error.context?.field_name;
    if (
      error.reason === "flow_input_required_field_missing" &&
      (key === "json" || key === "structured") &&
      structured.keys.includes(key)
    ) {
      flushSync(() => setJsonErrors({ [key]: "missingValue" }));
      focusJson(key);
      return true;
    }
    return false;
  }

  const start = useMutation({
    // A run must never sit in the offline queue and start on reconnect.
    networkMode: "always",
    retry: false,
    mutationFn: send,
    onMutate: () => onPendingChange(true),
    onSettled: () => onPendingChange(false),
    onSuccess: (run, request) => {
      for (const { stepId, recording } of claim(request.step_inputs)) {
        void keeper.forgetPart(stepId, recording.sessionId, recording.index);
      }
      onStarted(run);
    },
    onError: (error, request) => {
      onReview(null);
      // A lost response can follow a successful start, including a tool call.
      if (!(error instanceof EneoApiError) || error.status === 408 || error.status >= 500) {
        void queryClient.invalidateQueries({ queryKey: runKeys.list(flow.id) });
        showFormProblem(
          [t("flow_runs_start_check_history"), ...errorReferenceLines(error, t)].join(" · "),
          t("flow_runs_start_unconfirmed")
        );
        return;
      }
      if (showJsonProblem(error)) return;
      const limit = inputSizeRefusal(error, t, locale, request.input_payload_json);
      if (limit) {
        showFormProblem(limit.message, t("flow_runs_input_too_large"), limit);
        return;
      }
      const message = refusalText(error, t);
      const targets = refusalTargets(error, contract);
      const first = targets[0];
      // The person fixes what the core refused in the form.
      if (first?.kind === "field") {
        flushSync(() =>
          setServer((current) => ({
            ...current,
            fields: { ...current.fields, [first.name]: message }
          }))
        );
        focusFirstControl(fieldAnchorId(formId, first.name));
        return;
      }
      if (first?.kind === "input") {
        flushSync(() =>
          setServer((current) => ({
            ...current,
            inputs: {
              ...current.inputs,
              ...Object.fromEntries(
                targets.flatMap((target) =>
                  target.kind === "input" ? [[target.stepId, message]] : []
                )
              )
            }
          }))
        );
        focusFileField(first.stepId);
        return;
      }
      // A republished flow may ask for other fields: read the contract again.
      void queryClient.invalidateQueries({ queryKey: runKeys.contract(flow.id) });
      if (error.reason === NOT_PUBLISHED) return;
      showFormProblem(
        error.reason === "flow_run_stale_version" ? t("flow_runs_version_changed") : message
      );
    }
  });

  async function submit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (preview) return;
    cancelReuse();
    if (checkingJson || !contractCurrent || start.isPending || waitingForText) return;
    if (reviewed) {
      if (reviewed.audioLossAccepted !== false) void startNow(reviewed);
      return;
    }
    if (reading.current.size) {
      announce(t("flow_runs_json_reading"));
      return;
    }
    const checked = structured ? checkStructuredInput(structured, jsonDraft) : null;
    const foundFields = fieldProblems(fields, values, speakerCountField);
    const foundInputs = inputProblems(contract, uploads);
    flushSync(() => {
      setSubmitted(true);
      setJsonErrors(checked?.errors ?? {});
      setFormProblem(null);
    });
    // Focus goes to the first problem in the order the form shows them.
    const focusField = () => {
      const firstField = fields.find(
        (field) => foundFields[field.name] || rejected.has(fieldAnchorId(formId, field.name))
      );
      if (firstField) {
        const anchor = fieldAnchorId(formId, firstField.name);
        if (focusFirstControl(anchor)) {
          document.getElementById(anchor)?.scrollIntoView?.({ block: "nearest" });
        } else {
          showFormProblem(
            fieldProblemText(
              firstField,
              foundFields[firstField.name] ?? (firstField.type === "date" ? "date" : "number"),
              t
            ),
            fieldLabel(firstField)
          );
        }
        return true;
      }
      const firstJson = structured?.keys.find((key) => checked?.errors[key] || fileErrors[key]);
      if (firstJson) {
        if (fileErrors[firstJson] && jsonDraft[firstJson]) {
          const notice = document.getElementById(
            `${structuredAnchor(formId, firstJson)}-unchanged`
          );
          notice?.focus();
          // Keep the recovery action visible above the footer on a phone.
          notice?.scrollIntoView?.({ block: "center" });
        } else {
          focusJson(firstJson);
        }
        return true;
      }
      if (freeTextNeeded && !freeText.trim()) {
        if (!focusFirstControl(freeTextAnchor)) {
          showFormProblem(t("flow_runs_free_text_required"), t("flow_runs_free_text"));
        }
        return true;
      }
      return false;
    };
    const focusInput = () => {
      // A recording still running is not a file yet.
      const recording = inputs.find((input) => recorders.current.get(input.step_id)?.busy());
      if (recording) {
        flushSync(() => setStopFirst(recording.step_id));
        focusFirstControl(inputAnchorId(formId, recording.step_id));
        return true;
      }
      const firstInput = inputs.find((input) => foundInputs[input.step_id]);
      if (firstInput) {
        const issue = foundInputs[firstInput.step_id];
        if (issue === "checking" || issue === "uploading") {
          document
            .getElementById(inputFileAnchorId(formId, firstInput.step_id))
            ?.scrollIntoView?.({ block: "center" });
          announce(inputProblemText(firstInput, issue, t, showFileStep));
        } else if (issue !== "document_text" || !focusDocumentProblem(formId, firstInput.step_id)) {
          focusFileField(firstInput.step_id);
        }
        return true;
      }
      if (offersMaxSpeakers(contract, speakerLabels) && speakerError) {
        focusFirstControl(speakerAnchor);
        return true;
      }
      return false;
    };
    if (inputsFirst ? focusInput() || focusField() : focusField() || focusInput()) return;
    if (exceedsAggregate(contract, uploads)) {
      showFormProblem(
        t("flow_runs_too_many_files_in_all", { count: contract.aggregate_max_files ?? 0 })
      );
      return;
    }
    if (blocked) {
      showFormProblem(t("flow_runs_blocked"));
      return;
    }
    const choices = {
      values,
      freeText,
      structured: checked?.answers,
      uploads,
      singleRecording,
      speakerLabels,
      maxSpeakers
    };
    const atRisk = excludedParts.some(
      ({ stepId, recording }) =>
        keeper.keeping(stepId, recording.sessionId, recording.index) !== "device"
    );
    const name = namedByForm ? "" : runLabel;
    const request = withRunLabel(runRequest(contract, choices), name);
    if (
      structured &&
      request.input_payload_json &&
      exceedsInlineLimit(request.input_payload_json, structured.max_bytes)
    ) {
      showFormProblem(
        t("flow_runs_json_error_large", { limit: formatBytes(structured.max_bytes, locale) }),
        t("flow_runs_input_too_large"),
        { budget: "answers" }
      );
      return;
    }
    let checkUnavailable = false;
    if (structured?.check_references && checked?.answers) {
      const result = await onCheckJson(contract.published_flow_version, checked.answers);
      if (result === null || !currentSelection(contract, uploads)) return;
      if (result instanceof EneoApiError) {
        if (showJsonProblem(result)) return;
        void queryClient.invalidateQueries({ queryKey: runKeys.contract(flow.id) });
        showFormProblem(
          result.reason === "flow_run_stale_version"
            ? t("flow_runs_version_changed")
            : refusalText(result, t),
          t("flow_runs_json_check_failed")
        );
        return;
      }
      checkUnavailable = result === "unavailable";
    }
    setUpdated(false);
    onReview({
      checkUnavailable,
      contract,
      uploads,
      request,
      summary: startSummary(contract, { ...choices, runLabel: name }, request),
      audioLossAccepted: atRisk ? false : null
    });
  }

  function currentSelection(version: RunContract, files: UploadsByStep) {
    const current = queryClient.getQueryState(runKeys.contract(flow.id));
    // A failed refresh has its own retry. Keep the review and the answers in place.
    if (current?.status === "error") return false;
    if (current?.status === "success" && current.data === version && isCurrent(files)) return true;
    onReview(null);
    showFormProblem(t("flow_runs_selection_changed"));
    return false;
  }

  async function startNow(review: Review) {
    if (!onlineManager.isOnline()) return;
    if (review.startInterrupted) onReview({ ...review, startInterrupted: false });
    // The final text of a recording heard whole may spare the run transcribing it again.
    const handles = [...recorders.current.values()];
    let interrupted = false;
    if (handles.some((recorder) => recorder.finishing())) {
      setWaitingForText(true);
      onPendingChange(true);
      announce(t("flow_transcript_live_waiting"));
      // Reconnecting before the transcript settles must not resume a start.
      const unsubscribe = onlineManager.subscribe((connected) => {
        if (!connected) interrupted = true;
      });
      try {
        await Promise.all(handles.map((recorder) => recorder.settled()));
      } finally {
        unsubscribe();
        setWaitingForText(false);
        onPendingChange(false);
      }
    }
    // The query may have refreshed while the live transcript was settling.
    if (!currentSelection(review.contract, review.uploads)) return;
    if (interrupted) {
      onReview({ ...review, startInterrupted: true });
      announce(t("flow_runs_start_interrupted"));
      return;
    }
    const liveTranscripts = Object.fromEntries(
      inputs.flatMap((input) => {
        const id = recorders.current
          .get(input.step_id)
          ?.liveTranscriptFor(doneKeys(review.uploads[input.step_id]));
        return id ? [[input.step_id, id]] : [];
      })
    );
    start.mutate(withLiveTranscripts(review.request, liveTranscripts));
  }

  // Only current inputs reach the review. Keep withdrawn drafts available
  // verbatim, even when they are unfinished or not valid JSON.
  const withdrawn = [...retired];
  if (apiOnly) {
    withdrawn.push(...carryFormAnswers(lastForm, null, values).withdrawn);
    for (const [name, value] of Object.entries(jsonDraft)) {
      if (value) withdrawn.push({ name, value });
    }
    if (freeText.trim()) withdrawn.push({ name: t("flow_runs_free_text"), value: freeText });
  }
  const previousInputs = withdrawn.map(({ name, value }, index) => (
    <TextArea
      key={`${index}-${name}`}
      label={t("flow_runs_json_previous", { name })}
      value={value}
      isReadOnly
      rows={3}
      width="100%"
      hasSpellCheck={false}
    />
  ));

  const excludedRecordings = <ExcludedRecordings parts={excludedParts} fileOf={fileOf} />;

  if (apiOnly) {
    const previous =
      lastForm.requires_json_input && !structuredInputFor(lastForm)
        ? null
        : startSummary(lastForm, {
            values: {},
            freeText: "",
            uploads,
            singleRecording,
            speakerLabels,
            maxSpeakers,
            runLabel
          });
    return (
      <div className="flex flex-col gap-4">
        <div
          ref={summaryRef}
          tabIndex={-1}
          className="rounded-ax-inner focus-visible:outline-ring focus-visible:outline-2 focus-visible:-outline-offset-2"
        >
          <JsonInputGuidance flow={flow} contract={contract} current={contractCurrent} />
        </div>
        {excludedRecordings}
        {previousInputs.length || (previous && !summaryIsEmpty(previous)) ? (
          <h3 className="text-ax-text m-0 text-base font-semibold">
            {t("flow_runs_previous_input")}
          </h3>
        ) : null}
        {previousInputs}
        {previous && <RunInputDetails summary={previous} />}
      </div>
    );
  }

  const fieldsBlock = (
    <Fragment key="fields">
      {reuseControl}

      {fields.map((field) => (
        <RunFormFieldControl
          key={field.name}
          formId={formId}
          field={field}
          value={formEntry(values, field.name)}
          onChange={(value) => {
            editInput();
            applyValues({ [field.name]: value });
          }}
          onEntryErrorChange={(invalid) => reportEntry(fieldAnchorId(formId, field.name), invalid)}
          message={fieldMessage(field)}
        />
      ))}

      {previousInputs}
      {structured && (
        <>
          {structured.keys.length > 1 && (
            <p className="text-ax-text-secondary m-0 text-sm">
              {t(structured.check_references ? "flow_runs_json_pair_check" : "flow_runs_json_pair")}
            </p>
          )}
          {structured.keys.map((name) => (
            <StructuredRunField
              key={`${contract.published_flow_version}-${name}`}
              formId={formId}
              name={name}
              multiple={structured.keys.length > 1}
              checkReferences={structured.check_references}
              value={jsonDraft[name] ?? ""}
              problem={jsonErrors[name]}
              readError={fileErrors[name]}
              onReadError={(message) => {
                // Commit the block before the file read releases its synchronous submit guard.
                flushSync(() => setFileErrors((previous) => ({ ...previous, [name]: message })));
              }}
              onReading={trackRead}
              onChange={(value, problem) => {
                clearAnswerLimit();
                setJsonDraft((previous) => ({ ...previous, [name]: value }));
                if (fileErrors[name])
                  setFileErrors((previous) => ({ ...previous, [name]: undefined }));
                if (jsonErrors[name] !== problem)
                  setJsonErrors((previous) => ({ ...previous, [name]: problem }));
              }}
            />
          ))}
          <p className="text-ax-text-secondary m-0 text-sm">
            {t("flow_runs_json_limits", {
              source: formatBytes(MAX_JSON_SOURCE_BYTES, locale),
              total: formatBytes(structured.max_bytes, locale)
            })}
          </p>
          <JsonInputGuidance flow={flow} contract={contract} current={contractCurrent} />
        </>
      )}
      {freeTextForm ? (
        <div id={freeTextAnchor}>
          <TextArea
            label={t("flow_runs_free_text")}
            description={t("flow_runs_free_text_hint")}
            value={freeText}
            onChange={(next) => {
              editInput();
              changeFreeText(next);
            }}
            rows={5}
            width="100%"
            status={
              freeTextMissing
                ? { type: "error", message: t("flow_runs_free_text_required") }
                : undefined
            }
            {...(freeTextNeeded ? { isRequired: true } : { isOptional: true })}
          />
        </div>
      ) : null}
    </Fragment>
  );
  const inputsBlock = (
    <Fragment key="inputs">
      {mixed && inputs.length > 0 && (
        <div>
          <h3 className="text-ax-text m-0 text-base font-semibold">
            {t(
              inputs.some((input) => input.required)
                ? "flow_runs_attachments_required"
                : "flow_runs_attachments"
            )}
          </h3>
          <p className="text-ax-text-secondary m-0 mt-1 text-sm">
            {t("flow_runs_attachments_hint")}
          </p>
        </div>
      )}
      {inputs.map((input) => (
        <RunFileInput
          key={input.step_id}
          formId={formId}
          input={input}
          showStep={showFileStep}
          showUploadHint={!mixed && input === inputs[0]}
          entries={uploads[input.step_id] ?? []}
          reserved={reserved[input.step_id]}
          {...fileFeedback(input)}
          onAdd={(files) => {
            clearInputProblem(input);
            add(input, files);
          }}
          reuseOptions={reusableFiles(inputs, uploads, input, reserved[input.step_id])}
          onReuse={(entry) => {
            clearInputProblem(input);
            reuse(input, entry);
          }}
          onMove={(key, delta) => {
            clearInputProblem(input);
            move(input.step_id, key, delta);
          }}
          onRemove={(key) => {
            clearInputProblem(input);
            const recorded = uploads[input.step_id]?.find((entry) => entry.key === key)?.recording;
            if (recorded) void keeper.forgetPart(input.step_id, recorded.sessionId, recorded.index);
            remove(input.step_id, key);
          }}
          onRetry={(key) => {
            clearInputProblem(input);
            retry(input.step_id, key);
          }}
          fileOf={fileOf}
          recorder={
            input.input_format === "audio" ? (
              <RunRecorder
                reserve={reserveRecording}
                flowId={flow.id}
                input={input}
                live={contract.transcription?.live}
                entries={uploads[input.step_id] ?? []}
                onPart={(file, recording, label, selectedFor) => {
                  clearInputProblem(input);
                  return add(input, [file], { recording, label, selectedFor })[0]?.key;
                }}
                keeper={keeper}
                publishedFlowVersion={contract.published_flow_version ?? null}
                onSaveForLater={onSaveForLater}
                onDiscard={(keys) => {
                  clearInputProblem(input);
                  for (const key of keys) remove(input.step_id, key);
                }}
                handleRef={recorderRef(input.step_id)}
              />
            ) : null
          }
          singleRecording={{
            offered: offersSingleRecording(contract, input, uploads[input.step_id]),
            value: singleRecording.has(input.step_id),
            onChange: (on) => {
              editInput();
              setGroupedFiles((current) => {
                const next = new Map(current);
                if (on) next.set(input.step_id, new Set(doneKeys(uploads[input.step_id])));
                else next.delete(input.step_id);
                return next;
              });
            }
          }}
        />
      ))}

      {labels?.selectable ? (
        <CheckboxInput
          label={t("flow_runs_speaker_labels")}
          description={t("flow_runs_speaker_labels_hint")}
          value={labelsSpeakers(contract, speakerLabels)}
          onChange={(next) => {
            editInput();
            setSpeakerLabels(next);
          }}
        />
      ) : null}
      {maxSpeakerOption && offersMaxSpeakers(contract, speakerLabels) ? (
        <div id={speakerAnchor}>
          <NumberInput
            controlClassName="min-h-8"
            onEntryErrorChange={(error) => reportEntry(speakerAnchor, error != null)}
            status={
              speakerError
                ? {
                    type: "error",
                    message:
                      invalidSpeakerLimit && !Number.isSafeInteger(maxSpeakers)
                        ? t("flow_runs_field_range")
                        : t("flow_runs_speaker_limit_invalid")
                  }
                : undefined
            }
            label={t("flow_runs_max_speakers")}
            description={
              maxSpeakerOption.default != null
                ? t("flow_runs_max_speakers_default", { count: maxSpeakerOption.default })
                : t("flow_runs_max_speakers_automatic")
            }
            value={maxSpeakers}
            onChange={(next) => {
              editInput();
              setMaxSpeakers(next ?? null);
            }}
            isIntegerOnly
            hasClear
            isOptional
            width="100%"
          />
        </div>
      ) : null}
    </Fragment>
  );

  return (
    <>
      {reviewed ? (
        <StartRunSummary
          summary={reviewed.summary}
          showFieldUsage={reviewed.contract === contract && contractCurrent}
          jsonSteps={
            flow.permissions.can_edit && flow.id === reviewed.contract.flow_id
              ? reviewed.contract.json_input_steps
              : undefined
          }
          takesInput={takesInput(flow, reviewed.contract)}
          headingRef={summaryHeading}
          notices={
            <>
              {!online ? (
                <Banner
                  id={`${formId}-offline`}
                  status="warning"
                  title={t("offline_banner_title")}
                  description={t(
                    start.isPending
                      ? "flow_runs_start_awaiting_response"
                      : "flow_runs_start_offline"
                  )}
                  collapsible={false}
                />
              ) : reviewed.startInterrupted ? (
                <Banner
                  id={`${formId}-interrupted`}
                  status="warning"
                  title={t("flow_runs_not_started")}
                  description={t("flow_runs_start_interrupted")}
                  collapsible={false}
                />
              ) : (
                reviewed.checkUnavailable && (
                  <Banner
                    id={`${formId}-json-warning`}
                    status="warning"
                    title={t("flow_runs_json_check_unavailable")}
                    description={t("flow_runs_json_check_recovery")}
                    collapsible={false}
                  />
                )
              )}
              {excludedRecordings}
              {reviewed.audioLossAccepted !== null && (
                <CheckboxInput
                  label={t("flow_runs_recording_accept_loss")}
                  value={reviewed.audioLossAccepted}
                  isDisabled={start.isPending || waitingForText}
                  onChange={(accepted) => onReview({ ...reviewed, audioLossAccepted: accepted })}
                />
              )}
              <ContractNotices
                flow={flow}
                contract={reviewed.contract}
                toolNoticeId={toolNoticeId}
              />
            </>
          }
        />
      ) : null}
      {comparison}
      {/* The form owns the uploads and recordings throughout both reviews. */}
      <form
        id={formId}
        hidden={!!reviewed || !!preview}
        inert={checkingJson || !!preview}
        noValidate
        onSubmit={submit}
        className="flex flex-col gap-5 [&_.astryx-field-label]:flex-wrap [&_.astryx-field-label]:wrap-anywhere [&_:focus]:scroll-my-4 [&_button:focus]:scroll-my-12"
      >
        {updatedVersion != null && (
          <Banner status="info" title={t("flow_runs_version_changed")} collapsible={false} />
        )}
        {!reviewed && excludedRecordings}
        <ContractNotices flow={flow} contract={contract} />
        {requirements.size > 1 && (
          <p className="text-ax-text m-0 text-sm">
            {t("flow_runs_needs", { items: format.list([...requirements]) })}
          </p>
        )}
        {/* Only there with a problem: an empty box would add a second gap to the form's rhythm. */}
        {formProblem || tooManyInAll ? (
          <div
            ref={summaryRef}
            tabIndex={-1}
            className="focus-visible:outline-ring focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            <Banner
              role="alert"
              status="error"
              title={formProblem?.title ?? t("flow_runs_not_started")}
              description={
                formProblem?.message ??
                t("flow_runs_too_many_files_in_all", { count: contract.aggregate_max_files ?? 0 })
              }
              collapsible={false}
            />
          </div>
        ) : null}

        {/* Keyed: a contract read again keeps each block, and a running recording, mounted. */}
        {inputsFirst ? [inputsBlock, fieldsBlock] : [fieldsBlock, inputsBlock]}
        {/* What the run is called is optional: it comes last, so the form opens with the input. A
          form field that names the run (its run_label role) already asks it. */}
        {!namedByForm && (
          <RunLabelField
            value={runLabel}
            onChange={(next) => {
              editInput();
              setRunLabel(next);
            }}
          />
        )}
      </form>
    </>
  );
}

/**
 * Starts a run of a published flow from its run contract: the form fields,
 * each step's files (uploaded as they are picked), the transcription choices
 * the flow offers, and what keeps it from running. Problems show at the
 * field they concern, focus moves to the first, and a refusal from the core
 * lands at the field it names. A form that can be sent shows a summary of
 * what the run is sent before it starts, as the dialog's last step.
 */
export function StartRunDialog({
  flow,
  open,
  onOpenChange,
  onStarted
}: {
  flow: FlowPublic;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onStarted: (run: RunPublic) => void;
}) {
  const t = useTranslations();
  // A phone gets the whole screen (the form is long and the keyboard takes half of it) and a
  // footer that stacks with the primary action first, under the thumb. Held sideways it is wider
  // than a phone but just as short: the whole screen still, so the form scrolls above its footer.
  const phone = useMediaQuery(PHONE_QUERY);
  const whole = usePhoneScreen();
  const formId = useId();
  const toolNoticeId = useId();
  const announce = useAnnounce();
  const online = useOnline();
  const [pending, setPending] = useState(false);
  const reviewButton = useRef<HTMLButtonElement>(null);
  const [check, setCheck] = useState<AbortController | null>(null);
  useEffect(() => () => check?.abort(), [check]);
  const [confirmClose, setConfirmClose] = useState(false);
  // What closing would throw away: a recording, or what was filled in and uploaded.
  const [closeLoses, setCloseLoses] = useState<"recording" | "input">("recording");
  // What the run is sent, while the summary step shows; null on the form.
  const [reviewed, setReviewed] = useState<Review | null>(null);
  const [preview, setPreview] = useState<AnswerPreview | null>(null);
  const summaryHeading = useRef<HTMLHeadingElement>(null);
  const reviewOpenedAt = useRef(0);
  const previewPress = useRef<{ at: number; bounds: DOMRect } | null>(null);
  const form = useRef<StartRunFormHandle>(null);
  // Read once per opening: a read when the person comes back to the tab (a phone that was locked
  // mid-recording) would only risk the form; a start the republished flow refuses reads it again.
  const contract = useQuery({
    ...runContractQueryOptions(flow.id),
    enabled: open,
    refetchOnWindowFocus: false
  });

  // A refresh keeps the form. Closing or removing its contract unmounts it,
  // so its preview, summary and pending check must end together.
  if ((!open || !contract.data) && (preview || reviewed || check)) {
    setPreview(null);
    setReviewed(null);
    setCheck(null);
  }

  const apiOnly = contract.data?.requires_json_input === true && !structuredInputFor(contract.data);
  // Keep the last successful response during a refresh so an open step keeps focus.
  const contractCurrent = contract.isSuccess;
  const unpublished =
    contract.error instanceof EneoApiError && contract.error.reason === NOT_PUBLISHED;
  const refreshErrorId = `${formId}-refresh`;
  const part = t(reviewed ? "flow_runs_start_part_review" : "flow_runs_start_part_input");

  const previousRead = useRef<{ data: RunContract; failed: boolean } | null>(null);
  useEffect(() => {
    // A refresh can remove Retry or replace the focused field. Only restore
    // focus when the person hasn't moved to a different control.
    const previous = previousRead.current;
    previousRead.current =
      open && contract.data ? { data: contract.data, failed: contract.isRefetchError } : null;
    if (
      open &&
      previous &&
      !previous.failed &&
      contract.isRefetchError &&
      (document.activeElement === reviewButton.current || document.activeElement === document.body)
    ) {
      // The fixed footer can leave both the explanation and Retry above the visible area.
      focusFirstControl(refreshErrorId);
      document.getElementById(refreshErrorId)?.scrollIntoView?.({ block: "start" });
    }
    if (
      previous &&
      (previous.failed || previous.data !== contract.data) &&
      contractCurrent &&
      open &&
      !apiOnly &&
      document.activeElement === document.body
    ) {
      if (reviewed) summaryHeading.current?.focus();
      else form.current?.focusForm();
    }
  }, [
    open,
    contract.data,
    contract.isRefetchError,
    contractCurrent,
    apiOnly,
    reviewed,
    refreshErrorId
  ]);

  function review(next: Review | null) {
    flushSync(() => setReviewed(next));
    if (next && !reviewed) {
      reviewOpenedAt.current = performance.now();
      summaryHeading.current?.focus();
    }
  }

  function backToForm() {
    review(null);
    form.current?.focusForm();
  }

  async function checkJson(version: number, answers: StructuredAnswers) {
    const controller = new AbortController();
    setCheck(controller);
    announce(t("flow_runs_json_check_pending"));
    const result = await checkRunJson(flow.id, version, answers, controller.signal);
    // Only the dialog cancels this signal. The API handles its own timeout.
    if (controller.signal.aborted) return null;
    if (result instanceof EneoApiError && result.reason === NOT_PUBLISHED) {
      // Keep the check pending until the form can offer Retry or show the new version.
      await contract.refetch();
      if (!controller.signal.aborted) setCheck(null);
      return null;
    }
    flushSync(() => setCheck(null));
    return result;
  }

  function cancelCheck() {
    check?.abort();
    flushSync(() => setCheck(null));
    reviewButton.current?.focus();
  }

  function requestOpenChange(next: boolean) {
    if (!next && pending) return;
    if (!next) {
      form.current?.cancelReuse();
      if (preview) return;
    }
    if (!next && check) {
      check.abort();
      setCheck(null);
    }
    // A recording exists only in this form: closing it throws the recording away.
    if (!next && form.current?.holdsRecording()) {
      setCloseLoses("recording");
      setConfirmClose(true);
      return;
    }
    if (!next && form.current?.holdsInput()) {
      setCloseLoses("input");
      setConfirmClose(true);
      return;
    }
    onOpenChange(next);
  }

  let content: React.ReactNode = null;
  if (open) {
    if (blockingError(contract)) {
      content = (
        <ListError
          error={contract.error}
          title={t("flow_runs_contract_failed")}
          onRetry={() => void contract.refetch()}
          isRetrying={contract.isFetching}
        />
      );
    } else if (contract.data === undefined) {
      content = <LoadingState label={t("flow_runs_contract_loading")} />;
    } else {
      // A failed read again keeps the form: unmounting it would stop a recording and drop what
      // was filled in.
      content = (
        <>
          <div id={refreshErrorId} className="mb-5 empty:hidden">
            <RefreshError
              queries={[contract]}
              title={unpublished ? t("flow_runs_not_published") : undefined}
              description={unpublished ? t("flow_runs_unpublished_retry") : undefined}
            />
          </div>
          <StartRunForm
            flow={flow}
            contract={contract.data}
            contractCurrent={contractCurrent}
            formId={formId}
            summaryHeading={summaryHeading}
            toolNoticeId={toolNoticeId}
            reviewed={reviewed}
            onReview={review}
            preview={preview}
            onPreview={setPreview}
            online={online}
            checkingJson={!!check}
            onCheckJson={checkJson}
            onPendingChange={setPending}
            onStarted={onStarted}
            onSaveForLater={() => {
              toast.success(t("flow_transcript_save_later_done"));
              onOpenChange(false);
            }}
            handleRef={form}
          />
        </>
      );
    }
  }

  // A second tap can land on Cancel (phone) or Review (desktop) after the
  // footer changes. Allow keyboard actions and taps elsewhere immediately.
  function guardPreviewPress(event: React.MouseEvent<HTMLDivElement>) {
    if (!event.detail) return;
    if (preview) {
      const button = event.target instanceof Element && event.target.closest("button");
      if (button)
        previewPress.current = { at: event.timeStamp, bounds: button.getBoundingClientRect() };
      return;
    }
    const last = previewPress.current;
    if (!last || event.timeStamp - last.at >= 500) return;
    const { left, right, top, bottom } = last.bounds;
    if (
      event.clientX >= left &&
      event.clientX <= right &&
      event.clientY >= top &&
      event.clientY <= bottom
    ) {
      event.preventDefault();
      event.stopPropagation();
    }
  }

  const previewTitle = preview && t("flow_run_more_reuse_title", { version: preview.version });
  const secondary = preview ? (
    <RunFormAction
      key="keep"
      type="button"
      label={t(preview.replaces ? "flow_run_more_reuse_keep" : "back")}
      onClick={() => form.current?.cancelReuse()}
    />
  ) : apiOnly ? (
    <RunFormAction key="close" label={t("close")} onClick={() => requestOpenChange(false)} />
  ) : reviewed ? (
    <RunFormAction key="back" label={t("back")} isDisabled={pending} onClick={backToForm} />
  ) : (
    <RunFormAction
      key="cancel"
      label={t(check ? "flow_runs_json_check_cancel" : "cancel")}
      onClick={check ? cancelCheck : () => requestOpenChange(false)}
    />
  );
  const toolSteps = reviewed?.contract.tool_step_orders;
  const reviewDescriptions = [
    reviewed && !online && `${formId}-offline`,
    online && reviewed?.startInterrupted && `${formId}-interrupted`,
    online && !reviewed?.startInterrupted && reviewed?.checkUnavailable && `${formId}-json-warning`,
    reviewed && toolSteps?.length !== 0 && toolNoticeId
  ]
    .filter(Boolean)
    .join(" ");
  const startLabel =
    toolSteps == null
      ? t("flow_runs_start_tools_unknown")
      : toolSteps.length > 0
        ? t("flow_runs_start_with_tools")
        : t("flow_runs_start_submit");
  const primary = preview ? (
    <RunFormAction
      key="apply"
      type="button"
      label={t(preview.replaces ? "flow_run_more_reuse_replace" : "flow_run_more_reuse_apply")}
      variant={preview.replaces ? "destructive" : "primary"}
      onClick={() => form.current?.confirmReuse()}
    />
  ) : contract.data && !apiOnly ? (
    <RunFormAction
      key="next"
      ref={reviewButton}
      type="submit"
      form={formId}
      variant="primary"
      label={reviewed ? startLabel : t("flow_runs_summary_next")}
      onClick={(event) => {
        // Review becomes Start in place. Touch browsers can report both taps
        // as single clicks. Keyboard and assistive clicks have no click count.
        if (!reviewed || event.detail === 0) return;
        if (event.detail > 1 || performance.now() - reviewOpenedAt.current < 500) {
          event.preventDefault();
          summaryHeading.current?.focus();
        }
      }}
      aria-describedby={contractCurrent ? reviewDescriptions || undefined : refreshErrorId}
      isDisabled={
        !contractCurrent || (!!reviewed && !online) || reviewed?.audioLossAccepted === false
      }
      isLoading={pending || !!check}
      isInterruptible={!check}
    />
  ) : null;

  return (
    <>
      <Dialog
        isOpen={open}
        onOpenChange={check ? cancelCheck : requestOpenChange}
        purpose={apiOnly ? "info" : "form"}
        variant={whole && !apiOnly ? "fullscreen" : "standard"}
        width={apiOnly ? "30rem" : "40rem"}
        maxHeight="90dvh"
      >
        <RunDialogLayout
          label={previewTitle ?? (apiOnly ? t("flow_runs_json_input_title") : part)}
          focusContent={!!preview}
          focusable={!!reviewed || apiOnly}
          header={
            <DialogHeader
              title={previewTitle ?? t("flow_runs_start_title", { name: flow.name })}
              // Where the person is: nothing starts until the second part.
              subtitle={
                check
                  ? t("flow_runs_json_check_pending")
                  : contract.data && !apiOnly && !preview
                    ? part
                    : undefined
              }
              onOpenChange={preview || check || pending ? undefined : requestOpenChange}
            />
          }
          content={open ? content : null}
          footer={
            open ? (
              <LayoutFooter>
                <div
                  onClickCapture={guardPreviewPress}
                  className={cn(
                    "flex gap-2",
                    phone ? "flex-col [&>*]:w-full" : "flex-wrap justify-end"
                  )}
                >
                  {/* Keep DOM order visual. In a comparison, Tab reaches Keep before Replace. */}
                  {phone && !preview ? [primary, secondary] : [secondary, primary]}
                </div>
              </LayoutFooter>
            ) : null
          }
        />
      </Dialog>
      <AlertDialog
        isOpen={confirmClose}
        onOpenChange={setConfirmClose}
        {...(closeLoses === "recording"
          ? {
              title: t("flow_transcript_close_title"),
              description: t("flow_transcript_close_body"),
              actionLabel: t("flow_transcript_close_confirm"),
              cancelLabel: t("flow_transcript_close_cancel")
            }
          : {
              title: t("flow_run_dialog_close_confirm_title"),
              description: t("flow_run_dialog_close_confirm_message"),
              actionLabel: t("flow_run_dialog_close_confirm_discard"),
              cancelLabel: t(apiOnly ? "back" : "flow_run_dialog_close_confirm_keep")
            })}
        onAction={() => {
          setConfirmClose(false);
          if (closeLoses === "recording") form.current?.discardRecordings();
          onOpenChange(false);
        }}
      />
    </>
  );
}
