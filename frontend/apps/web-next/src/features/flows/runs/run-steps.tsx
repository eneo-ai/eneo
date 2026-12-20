import { LazyCollapsible } from "@/components/astryx/collapsible";
import { HStack } from "@astryxdesign/core/HStack";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Text } from "@astryxdesign/core/Text";
import { Token } from "@astryxdesign/core/Token";
import { VStack } from "@astryxdesign/core/VStack";
import { useFormatter, useLocale, useTranslations } from "use-intl";
import { TriangleAlert } from "lucide-react";
import { useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { StatusLabel } from "@/components/composites/status-label";
import { LongMaterialCoverage } from "../long-material-coverage";
import { CitationSummary } from "./run-citations";
import { CopyButton } from "./run-copy";
import { formatSeconds, formatStepTokens } from "./run-format";
import { JsonBlock, JsonValue } from "./run-json";
import { runErrorText, stepWarningText, type Translator } from "./run-messages";
import { isJsonObject } from "../editor/step-types";
import {
  nextStepOrder,
  outputStructured,
  outputText,
  stepNeverRan,
  type RunStepView
} from "./run-progress";
import { RunFiles, RunInputFiles } from "./run-files";
import { isTerminal, NOT_RUN_STEP_VIEW, stepStatusView } from "./run-status";
import { StepPromptDetails } from "./run-step-details";
import {
  StepLiveFallback,
  StepRejectedOutput,
  StepRuntimeInputSummary,
  StepSectionReading,
  StepTemplateProvenance,
  StepTranscriptionFacts
} from "./run-step-extras";
import { runtimeInputSummary, speakerMapping, stepInputRest } from "./run-step-facts";
import { StepSpeakerMapping } from "./run-step-speakers";
import { RunText } from "./run-text";
import { TranscriptSlot } from "./run-transcript";
import type { RunStep } from "./runs-api";

type Translate = ReturnType<typeof useTranslations>;

export function stepTitle(step: Pick<RunStepView, "order" | "label">, t: Translate): string {
  return step.label.trim()
    ? t("flow_runs_step_title", { order: step.order, label: step.label.trim() })
    : t("flow_runs_step_title_unnamed", { order: step.order });
}

/** The id of a step's card on the run page, to go to it. */
export function runStepAnchorId(order: number): string {
  return `flow-run-step-${order}`;
}

/** Brings a step's card into view and moves focus to it. */
export function showRunStep(order: number): void {
  const card = document.getElementById(runStepAnchorId(order));
  if (!card) return;
  const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  card.scrollIntoView?.({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
  card.focus({ preventScroll: true });
}

function stepDurationMs(result: RunStep): number | null {
  if (!result.started_at || !result.finished_at) return null;
  const ms = Date.parse(result.finished_at) - Date.parse(result.started_at);
  return Number.isFinite(ms) && ms >= 0 ? ms : null;
}

/** A transcript's fold: named for the speakers too when the step identified them. */
function transcriptTitle(step: Pick<RunStepView, "speakerIdentification">, t: Translate) {
  return step.speakerIdentification
    ? t("flow_runs_transcript_and_speakers")
    : t("flow_runs_transcript_heading");
}

/**
 * The order of the earlier step that wrote the same text, for a step that put
 * that text in a file (a document template): its text adds nothing to read.
 */
function sameTextAs(steps: readonly RunStepView[], index: number): number | null {
  const result = steps[index]?.result;
  if (result?.status !== "completed" || (result.result_files ?? []).length === 0) return null;
  const payload = result.output_payload_json;
  const text = outputText(payload);
  if (text === null || outputStructured(payload) !== undefined || speakerMapping(payload)) {
    return null;
  }
  const earlier = steps
    .slice(0, index)
    .filter((step) => step.result && outputText(step.result.output_payload_json) === text);
  return earlier.at(-1)?.order ?? null;
}

/**
 * What a step produced, expanded on demand beside a copy button: the speakers a
 * speaker-mapping step named, a structured value (marked as JSON), or text
 * (rendered as Markdown, its line breaks kept, in a box that scrolls past a
 * height); text an earlier step wrote already (`sameAs`) is named, not shown
 * again. A step whose text is its transcript shows the transcript
 * (`transcript`) under `transcriptLabel`, and leaves copying to the
 * transcript's export: the text here has no corrections. The transcript is
 * open while the run goes on or awaits review, and closed on a run that had
 * ended when the page showed it.
 */
function StepOutput({
  flowId,
  runId,
  result,
  transcript = null,
  transcriptLabel,
  runSettled,
  sameAs
}: {
  flowId: string;
  runId: string;
  result: RunStep;
  transcript?: HTMLElement | null;
  transcriptLabel: string;
  runSettled: boolean;
  sameAs: number | null;
}) {
  const t = useTranslations();
  const [toggled, setToggled] = useState<boolean | null>(null);
  // Read once: a run that ends while it is read does not fold it.
  const [settledAtFirst] = useState(runSettled);
  // A transcript can arrive after the card: the default follows it.
  const open = toggled ?? (transcript !== null && !settledAtFirst);
  const payload = result.output_payload_json;
  const structured = outputStructured(payload);
  const text = outputText(payload);
  if (structured === undefined && text === null) {
    return (
      <Text type="supporting" as="p">
        {t("flow_runs_output_none")}
      </Text>
    );
  }
  if (sameAs !== null && !transcript) {
    return (
      <Text type="supporting" as="p">
        {t("flow_runs_step_output_same_as", { order: sameAs })}
      </Text>
    );
  }
  return (
    <HStack gap={2} vAlign="start">
      <LazyCollapsible
        className="min-w-0 flex-1"
        isOpen={open}
        onOpenChange={setToggled}
        chevronPosition="start"
        trigger={
          <span className="block py-1.5 text-sm font-medium">
            {transcript ? transcriptLabel : t("flow_runs_step_output")}
          </span>
        }
      >
        <VStack gap={1} paddingBlockStart={2}>
          {speakerMapping(payload) ? (
            <StepSpeakerMapping flowId={flowId} runId={runId} payload={payload} />
          ) : structured !== undefined ? (
            <VStack gap={1} hAlign="start">
              <Token size="sm" label={t("flow_run_more_json")} />
              <JsonValue value={structured} />
            </VStack>
          ) : transcript ? (
            <TranscriptSlot host={transcript} isOpen={open} />
          ) : (
            <StepOutputText payload={payload} />
          )}
        </VStack>
      </LazyCollapsible>
      {transcript ? null : (
        // Centred on the trigger's row, which is 4 px taller than the button.
        <span className="pt-0.5">
          <CopyButton label={t("flow_run_more_copy_output")} value={structured ?? text} />
        </span>
      )}
    </HStack>
  );
}

/** A step's text output, and that it is shortened when the core cut it. */
function StepOutputText({ payload }: { payload: RunStep["output_payload_json"] }) {
  const t = useTranslations();
  return (
    <>
      <StepText text={outputText(payload) ?? ""} />
      {payload?.text_overflow ? (
        <Text type="supporting" as="p">
          {t("flow_runs_output_overflow")}
        </Text>
      ) : null}
    </>
  );
}

/**
 * What a transcribing step wrote, where its transcript cannot show: with the
 * copy `StepOutput` leaves to the transcript, since this is the text on screen.
 */
export function StepTextInsteadOfTranscript({
  payload
}: {
  payload: RunStep["output_payload_json"];
}) {
  const t = useTranslations();
  return (
    <HStack gap={2} vAlign="start">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <StepOutputText payload={payload} />
      </div>
      <CopyButton label={t("flow_run_more_copy_output")} value={outputText(payload)} />
    </HStack>
  );
}

/**
 * A step's text in a soft box that wraps and, past a height, scrolls. `label`
 * names the box for a keyboard or screen reader; it is the step's output
 * unless it says otherwise. `plain` is for what a person wrote: input is shown
 * as it was sent, while a step's output is Markdown.
 */
export function StepText({
  text,
  label,
  plain = false
}: {
  text: string;
  label?: string;
  plain?: boolean;
}) {
  const t = useTranslations();
  return (
    <ScrollableArea
      axis="block"
      label={label ?? t("flow_runs_step_output")}
      className="bg-ax-sunken rounded-ax-inner focus-visible:outline-ring max-h-96 min-w-0 px-3 py-2 [overflow-wrap:anywhere] focus-visible:outline-2 focus-visible:-outline-offset-2"
    >
      {plain ? (
        <p className="text-ax-text m-0 text-sm leading-relaxed break-words whitespace-pre-wrap">
          {text}
        </p>
      ) : (
        <RunText text={text} />
      )}
    </ScrollableArea>
  );
}

/** Keys of a step's input that say how its text got there, not what it says. */
const INPUT_ORIGIN = new Set(["input_source", "used_question_binding"]);

/**
 * The text of an input that is nothing but a text: `text` and `source_text`
 * (the core sends the same words in both, or one empty) beside its origin,
 * flags that are off and empty lists. Null when it says anything more.
 */
function inputText({ text, source_text: source, ...rest }: Record<string, unknown>) {
  const words = text || source;
  if (typeof words !== "string" || !words.trim() || (text && source && text !== source)) {
    return null;
  }
  const nothingMore = Object.entries(rest).every(
    ([key, value]) =>
      INPUT_ORIGIN.has(key) || !value || (Array.isArray(value) && value.length === 0)
  );
  return nothingMore ? words : null;
}

/**
 * What an input without a text of its own says in words: how many files the
 * step read one at a time (the core leaves a note in place of their text), or
 * that it was sent nothing. Null for any other input.
 */
function inputSentence(rest: Record<string, unknown>, t: Translator): string | null {
  const runtime = rest.runtime_input;
  if (isJsonObject(runtime) && runtime.execution_mode === "per_source") {
    return t("flow_runs_input_per_file", { count: Number(runtime.files_count) || 0 });
  }
  const empty = (value: unknown) => typeof value === "string" && !value.trim();
  return empty(rest.text) && empty(rest.source_text) ? t("flow_runs_input_empty") : null;
}

function StepInputJson({ result, rest }: { result: RunStep; rest: Record<string, unknown> }) {
  const t = useTranslations();
  const [technicalOpen, setTechnicalOpen] = useState(false);
  const json = (
    <JsonBlock
      value={rest}
      copy={{ label: t("flow_run_more_copy_input"), value: result.input_payload_json }}
    />
  );
  // The diagnostic identifies how the text was made, not which fields it used.
  const composed =
    result.status === "completed" &&
    result.diagnostics?.some(
      (item) => item.code === "compose_text_used" && item.severity === "info"
    );
  const missingText = result.status === "failed" && result.document_text_missing === true;
  if (!composed && !missingText) return json;
  return (
    <VStack gap={2}>
      <Text as="p" size="sm">
        {t(missingText ? "flow_runs_document_required_hint" : "flow_runs_input_composed")}
      </Text>
      <LazyCollapsible
        isOpen={technicalOpen}
        onOpenChange={setTechnicalOpen}
        chevronPosition="start"
        trigger={<Text type="label">{t("flow_run_extras_failure_technical")}</Text>}
      >
        {json}
      </LazyCollapsible>
    </VStack>
  );
}

/**
 * What a step was sent, less what the card already shows (`stepInputRest`):
 * only a text as that text, none or files one at a time as a sentence,
 * anything else as JSON, with a button that copies it, or all of the JSON:
 * closed until asked for, and rendered only while open, since a large input
 * weighs on the page.
 */
function StepInput({ result }: { result: RunStep }) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const rest = stepInputRest(result);
  if (!rest) return null;
  const text = inputText(rest);
  const sentence = text === null ? inputSentence(rest, t) : null;
  const copyLabel = t("flow_run_more_copy_input");
  return (
    <LazyCollapsible
      className="min-w-0"
      isOpen={open}
      onOpenChange={setOpen}
      chevronPosition="start"
      trigger={
        <span className="block py-1.5 text-sm font-medium">{t("flow_run_step_input_show")}</span>
      }
    >
      <div className="pt-2">
        {text !== null ? (
          <HStack gap={2} vAlign="start">
            <div className="min-w-0 flex-1">
              <StepText text={text} label={t("flow_runs_input_heading")} plain />
            </div>
            <CopyButton label={copyLabel} value={text} />
          </HStack>
        ) : sentence !== null ? (
          <HStack gap={2} vAlign="start">
            <p className="text-ax-text m-0 min-w-0 flex-1 text-sm">{sentence}</p>
            <CopyButton label={copyLabel} value={result.input_payload_json} />
          </HStack>
        ) : (
          <StepInputJson result={result} rest={rest} />
        )}
      </div>
    </LazyCollapsible>
  );
}

/**
 * The transcript of a step whose result is something else: open while the run
 * goes on or awaits review, closed on a run that had ended when it was shown.
 */
function StepTranscriptSection({
  host,
  label,
  runSettled
}: {
  host: HTMLElement;
  label: string;
  runSettled: boolean;
}) {
  const [open, setOpen] = useState(!runSettled);
  return (
    <LazyCollapsible
      className="min-w-0"
      isOpen={open}
      onOpenChange={setOpen}
      chevronPosition="start"
      trigger={<span className="block py-1.5 text-sm font-medium">{label}</span>}
    >
      <div className="pt-2">
        <TranscriptSlot host={host} isOpen={open} />
      </div>
    </LazyCollapsible>
  );
}

function StepCard({
  flowId,
  runId,
  step,
  isNext,
  notRun,
  runSettled,
  sameAs,
  transcript,
  failureShown
}: {
  flowId: string;
  runId: string;
  step: RunStepView;
  isNext: boolean;
  /** The run's failure notice already says why this step failed. */
  failureShown: boolean;
  /** The run ended without the step starting. */
  notRun: boolean;
  /** The run has ended (`isTerminal`). */
  runSettled: boolean;
  /** The earlier step that wrote the same text (`sameTextAs`). */
  sameAs: number | null;
  /** The element the step's transcript renders into, when it has one to show. */
  transcript: HTMLElement | null;
}) {
  const t = useTranslations();
  const format = useFormatter();
  const locale = useLocale();
  const view = notRun ? NOT_RUN_STEP_VIEW : stepStatusView(step.status);
  const result = step.result;
  const runtime = result ? runtimeInputSummary(result) : null;
  const duration = result ? stepDurationMs(result) : null;
  // A failed attempt can contribute to the run total even when its
  // result has no counts. Don't claim that the entire usage is missing.
  const endedModelStep =
    !notRun &&
    (result?.status === "completed" || result?.status === "failed") &&
    result.started_at &&
    result.effective_prompt;
  const shownTokens = result
    ? formatStepTokens(result, locale, t, endedModelStep ? t("flow_run_step_tokens_missing") : null)
    : null;
  const title = stepTitle(step, t);
  const warnings = (result?.diagnostics ?? []).filter((item) => item.severity !== "info");
  // A transcribing step's text is its transcript: shown as its result. Any
  // other step that transcribed shows its transcript beside its result.
  const transcriptIsResult =
    transcript !== null &&
    Boolean(step.transcribeOnly) &&
    result?.status === "completed" &&
    outputText(result.output_payload_json) !== null;

  return (
    <article
      id={runStepAnchorId(step.order)}
      tabIndex={-1}
      aria-label={title}
      className="border-ax-border rounded-ax-element focus-visible:outline-ring flex min-w-0 scroll-mt-4 flex-col gap-3 border p-4 focus-visible:outline-2 focus-visible:outline-offset-2"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="text-ax-text text-base font-semibold break-words">{title}</h3>
        <StatusLabel status={view.tone} label={t(view.labelKey)} isPulsing={view.isPulsing} />
      </div>
      {isNext ? (
        <p className="text-ax-text-secondary text-sm">{t("flow_run_progress_next_step_hint")}</p>
      ) : null}
      {step.status === "running" ? (
        <p className="text-ax-text-secondary text-sm">
          {step.speakerIdentification
            ? t("flow_run_progress_transcribing_with_speakers_hint")
            : t("flow_run_progress_running_body")}
        </p>
      ) : null}
      {duration !== null || shownTokens !== null ? (
        <p className="text-ax-text-secondary text-sm">
          {[
            duration !== null
              ? t("flow_runs_step_took", { time: formatSeconds(duration / 1000, t) })
              : null,
            shownTokens
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      ) : null}
      {result?.status === "failed" && !notRun && !failureShown ? (
        <Banner
          status="error"
          title={t("flow_runs_step_failed_title")}
          description={
            result.error_code
              ? runErrorText({ code: result.error_code, details: null }, t)
              : t("flow_runs_error_unknown")
          }
          collapsible={false}
        />
      ) : null}
      {result?.status === "failed" && !notRun ? (
        <StepRejectedOutput payload={result.output_payload_json} />
      ) : null}
      {result ? <StepLiveFallback result={result} /> : null}
      {warnings.length > 0 ? (
        <ul className="text-ax-text m-0 flex max-w-prose flex-col gap-1 p-0 text-sm">
          {/* A code's text says nothing of the case, so two of one code read as one line. */}
          {[...new Set(warnings.map((item) => stepWarningText(item.code, t) ?? item.message))].map(
            (text) => (
              <li key={text} className="flex list-none items-start gap-2">
                <TriangleAlert
                  aria-hidden="true"
                  className="text-ax-warning mt-0.5 size-4 shrink-0"
                />
                <span>{text}</span>
              </li>
            )
          )}
        </ul>
      ) : null}
      {result?.long_material ? <LongMaterialCoverage coverage={result.long_material} /> : null}
      {result && result.status === "completed" ? (
        <div className="flex flex-col gap-2">
          <StepOutput
            flowId={flowId}
            runId={runId}
            result={result}
            transcript={transcriptIsResult ? transcript : null}
            transcriptLabel={transcriptTitle(step, t)}
            runSettled={runSettled}
            sameAs={sameAs}
          />
          <StepSectionReading payload={result.output_payload_json} />
          <StepTemplateProvenance payload={result.output_payload_json} />
          <RunFiles
            flowId={flowId}
            runId={runId}
            files={result.result_files ?? []}
            label={t("flow_runs_step_files", { step: title })}
          />
          <CitationSummary summary={result.citation_summary} />
        </div>
      ) : null}
      {result && (runtime || result.runtime_input_files_removed_at) ? (
        <div className="flex flex-col gap-1">
          <p className="text-ax-text text-sm font-medium">{t("flow_runs_step_input_files")}</p>
          {runtime ? <StepRuntimeInputSummary summary={runtime} /> : null}
          {result.runtime_input_files_removed_at ? (
            <p className="text-ax-text-secondary m-0 text-sm">
              {t(
                result.runtime_input_file_removal_status === "partial"
                  ? "flow_runs_step_input_files_partial"
                  : "flow_runs_step_input_files_removed",
                {
                  date: format.dateTime(new Date(result.runtime_input_files_removed_at), {
                    dateStyle: "long",
                    timeStyle: "short"
                  })
                }
              )}
            </p>
          ) : null}
          <RunInputFiles
            flowId={flowId}
            runId={runId}
            files={runtime?.files ?? []}
            label={t("flow_runs_step_input_files")}
          />
        </div>
      ) : null}
      {transcript && !transcriptIsResult ? (
        <StepTranscriptSection
          host={transcript}
          label={transcriptTitle(step, t)}
          runSettled={runSettled}
        />
      ) : null}
      {result ? <StepTranscriptionFacts result={result} /> : null}
      {result ? <StepInput result={result} /> : null}
      {result ? <StepPromptDetails result={result} /> : null}
    </article>
  );
}

/**
 * The run's steps in order, each with its status, how long it took and the
 * tokens it used in and out (or that its usage was not recorded), what it produced (text, a structured value,
 * the speakers it named, files; how it read long material and the document
 * template it filled), the sources it cited, what was sent in at run time,
 * how it transcribed audio, and why it failed when it did, with the answer
 * it gave that was not accepted. A step of an ended run that never started
 * reads "did not run". A running step says what it is doing and the step
 * next in turn says so. A step that transcribed audio shows its transcript
 * (`transcripts`, rendered by the page). Each card can be gone to
 * (`showRunStep`), as the failure notice does; the step that notice is
 * about (`failureShownFor`) does not say its failure a second time.
 */
export function RunSteps({
  flowId,
  runId,
  steps,
  runStatus = null,
  transcripts,
  failureShownFor = null
}: {
  flowId: string;
  runId: string;
  steps: readonly RunStepView[];
  /** The run's status, to tell a step that never ran from one that failed. */
  runStatus?: string | null;
  /** By step id, the element each step's transcript renders into (`useTranscriptHosts`). */
  transcripts?: ReadonlyMap<string, HTMLElement>;
  /** The order of the failed step the run's failure notice describes. */
  failureShownFor?: number | null;
}) {
  const t = useTranslations();
  if (steps.length === 0) {
    return <p className="text-ax-text-secondary text-sm">{t("flow_runs_steps_none")}</p>;
  }
  const next = nextStepOrder(steps);
  const runSettled = runStatus !== null && isTerminal(runStatus);
  return (
    <ol className="m-0 flex flex-col gap-3 p-0">
      {steps.map((step, index) => (
        <li key={step.order} className="list-none">
          <StepCard
            flowId={flowId}
            runId={runId}
            step={step}
            isNext={step.order === next}
            notRun={stepNeverRan(step, runStatus)}
            runSettled={runSettled}
            sameAs={sameTextAs(steps, index)}
            transcript={(step.result && transcripts?.get(step.result.step_id)) ?? null}
            failureShown={step.order === failureShownFor}
          />
        </li>
      ))}
    </ol>
  );
}
