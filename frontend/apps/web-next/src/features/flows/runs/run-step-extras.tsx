import { LazyCollapsible } from "@/components/astryx/collapsible";
import { Banner } from "@astryxdesign/core/Banner";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Token } from "@astryxdesign/core/Token";
import { useLocale, useTranslations } from "use-intl";
import { useState } from "react";
import { formatBytes } from "@/lib/format";
import { formatCount, formatSeconds } from "./run-format";
import { JsonValue } from "./run-json";
import {
  rejectedOutput,
  type RuntimeInputSummary,
  sectionReading,
  templateProvenance,
  transcriptionFacts
} from "./run-step-facts";
import type { RunStep } from "./runs-api";

const INPUT_FORMATS: ReadonlySet<string> = new Set(["audio", "document", "file"]);

type LiveFallbackReason = NonNullable<RunStep["live_fallback_reason"]>;

const LIVE_FALLBACK_REASON_KEYS = {
  not_received: "flow_run_live_fallback_not_received",
  not_found: "flow_run_live_fallback_not_found",
  already_bound: "flow_run_live_fallback_already_bound",
  files_mismatch: "flow_run_live_fallback_files_mismatch",
  unavailable: "flow_run_live_fallback_unavailable",
  no_timing: "flow_run_live_fallback_no_timing",
  duration_mismatch: "flow_run_live_fallback_duration_mismatch"
} as const satisfies Record<LiveFallbackReason, string>;

/**
 * Why a step's streamed audio was not written by its live text, and which
 * model transcribes it instead, in the open on the step: on a step that
 * failed or was cancelled too. It says the files were transcribed only once
 * the transcript is written; until then, that they are being or were to be.
 */
export function StepLiveFallback({
  result
}: {
  result: Pick<
    RunStep,
    "status" | "live_fallback_reason" | "transcript_origin" | "transcript_model_name"
  >;
}) {
  const t = useTranslations();
  const reason = result.live_fallback_reason;
  if (!reason) return null;
  const model = result.transcript_model_name;
  const transcribed = model
    ? t(
        result.transcript_origin === "batch"
          ? "flow_run_live_fallback_transcribed"
          : result.status === "running"
            ? "flow_run_live_fallback_transcribing"
            : "flow_run_live_fallback_planned",
        { model }
      )
    : null;
  // A state that lasts: no live region (AGENTS.md, Banner).
  return (
    <Banner
      status="info"
      title={t("flow_run_live_fallback_title")}
      description={[t(LIVE_FALLBACK_REASON_KEYS[reason]), transcribed].filter(Boolean).join(" ")}
    />
  );
}

/**
 * How a step read long material: in one go, or part by part, where each part
 * sat and whether the result keeps an entry per part or summarized them
 * into one.
 */
export function StepSectionReading({ payload }: { payload: RunStep["output_payload_json"] }) {
  const t = useTranslations();
  const reading = sectionReading(payload);
  if (!reading) return null;
  const count = reading.ranges.length;
  return (
    <div className="flex flex-col gap-0.5">
      <p className="text-ax-text-secondary m-0 text-sm">
        {count === 1
          ? t("flow_run_sections_read_one")
          : reading.result === "per_part"
            ? t("flow_run_sections_read_each", { count })
            : reading.result === "one"
              ? t("flow_run_sections_read_summarized", { count })
              : t("flow_run_journey_sections_read", { count })}
      </p>
      {count > 1 ? (
        <p className="text-ax-text-secondary m-0 text-xs">
          {t("flow_run_sections_positions")}{" "}
          {reading.ranges
            .map((range, index) =>
              t("flow_run_section_position", { index: index + 1, from: range.from, to: range.to })
            )
            .join(", ")}
        </p>
      ) : null}
    </div>
  );
}

/**
 * The answer a step gave that broke its format, decoded, as the diagnostic
 * it is: closed until asked for, since the step's error already says why.
 */
export function StepRejectedOutput({ payload }: { payload: RunStep["output_payload_json"] }) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const rejected = rejectedOutput(payload);
  if (!rejected) return null;
  return (
    <LazyCollapsible
      isOpen={open}
      onOpenChange={setOpen}
      chevronPosition="start"
      trigger={
        <span className="block py-1.5 text-sm font-medium">
          {t("flow_run_rejected_output_title")}
        </span>
      }
    >
      <div className="pt-2">
        {typeof rejected.value === "string" ? (
          <pre className="bg-ax-sunken rounded-ax-inner text-ax-text max-h-96 overflow-auto p-2 text-xs break-words whitespace-pre-wrap">
            {rejected.value}
          </pre>
        ) : (
          <JsonValue value={rejected.value} />
        )}
      </div>
    </LazyCollapsible>
  );
}

/** The Word template a step filled, by its name. The run header carries the flow's version. */
export function StepTemplateProvenance({ payload }: { payload: RunStep["output_payload_json"] }) {
  const t = useTranslations();
  const template = templateProvenance(payload);
  if (!template) return null;
  return (
    <div className="flex flex-col gap-0.5">
      <p className="text-ax-text m-0 text-sm font-medium">
        {t("flow_run_template_provenance_label")}
      </p>
      <p className="text-ax-text m-0 text-sm break-words">{template.name}</p>
    </div>
  );
}

/** A single document's text status appears with its name in the file list. */
export function StepRuntimeInputSummary({ summary }: { summary: RuntimeInputSummary }) {
  const t = useTranslations();
  const locale = useLocale();
  const facts = [
    summary.fileCount > 0 ? t("flow_run_runtime_input_files", { count: summary.fileCount }) : null,
    summary.extractedTextLength !== null
      ? t("flow_run_extracted_text_badge", {
          count: formatCount(summary.extractedTextLength, locale)
        })
      : null,
    summary.inputFormat
      ? t("flow_run_input_format_badge", {
          format: INPUT_FORMATS.has(summary.inputFormat)
            ? t(`flow_runtime_input_format_${summary.inputFormat}`)
            : summary.inputFormat
        })
      : null
  ].filter((fact): fact is string => fact !== null);
  if (facts.length === 0) return null;
  return (
    <>
      <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0">
        {facts.map((fact) => (
          <li key={fact} className="min-w-0">
            <Token size="sm" label={fact} />
          </li>
        ))}
      </ul>
      {summary.fileCount > 1 && summary.documentsWithText !== null ? (
        <p className="text-ax-text m-0 text-sm">
          {t("flow_run_documents_with_text", {
            found: summary.documentsWithText,
            total: summary.fileCount
          })}
        </p>
      ) : null}
    </>
  );
}

/**
 * How a step transcribed its audio: how many files, the language, how long
 * it took, the model and the speaker service, the transcript's size and
 * estimated tokens, and whether the speakers were labelled.
 */
export function StepTranscriptionFacts({
  result
}: {
  result: Pick<RunStep, "input_payload_json">;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const facts = transcriptionFacts(result);
  if (!facts) return null;
  const duration = (ms: number) => formatSeconds(ms / 1000, t);
  const items = [
    facts.files !== null
      ? [t("flow_run_more_transcription_files"), formatCount(facts.files, locale)]
      : null,
    facts.language ? [t("flow_run_more_transcription_language"), facts.language] : null,
    facts.elapsedMs !== null
      ? [t("flow_run_more_transcription_duration"), duration(facts.elapsedMs)]
      : null,
    facts.model ? [t("flow_run_more_transcription_model"), facts.model] : null,
    facts.speakerService
      ? [t("flow_run_more_transcription_speaker_service"), facts.speakerService]
      : null,
    facts.transcriptBytes !== null
      ? [t("flow_run_more_transcription_size"), formatBytes(facts.transcriptBytes, locale)]
      : null,
    facts.estimatedTokens !== null
      ? [t("flow_run_more_transcription_tokens"), formatCount(facts.estimatedTokens, locale)]
      : null
  ].filter((item): item is [string, string] => item !== null);
  const speakers =
    facts.speakers === "labelled"
      ? t("flow_run_more_speakers_labelled", {
          duration: facts.speakersElapsedMs !== null ? duration(facts.speakersElapsedMs) : "–"
        })
      : facts.speakers === "reduced_precision"
        ? t("flow_run_more_speakers_reduced")
        : facts.speakers === "skipped"
          ? t("flow_run_more_speakers_skipped")
          : null;
  if (items.length === 0 && !speakers) return null;
  return (
    <div className="flex flex-col gap-1">
      <p className="text-ax-text m-0 text-sm font-medium">{t("flow_run_more_transcription")}</p>
      {items.length > 0 ? (
        <MetadataList columns="multi">
          {items.map(([label, value]) => (
            <MetadataListItem key={label} label={label}>
              <span className="break-words">{value}</span>
            </MetadataListItem>
          ))}
        </MetadataList>
      ) : null}
      {speakers ? (
        <p
          className={`m-0 text-sm ${facts.speakers === "labelled" ? "text-ax-text-secondary" : "text-ax-warning"}`}
        >
          {speakers}
        </p>
      ) : null}
    </div>
  );
}
