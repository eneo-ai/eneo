import { Banner } from "@astryxdesign/core/Banner";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Text } from "@astryxdesign/core/Text";
import { useFormatter, useLocale, useTranslations } from "use-intl";
import { useId, type ReactNode, type Ref } from "react";
import { formatCalendarDate } from "@/lib/calendar-date";
import { formatBytes } from "@/lib/format";
import { StructuredPreview } from "./structured-run-fields";
import { fieldLabel } from "./run-contract";
import { inputLabel } from "./run-file-inputs";
import type { RunContract, RunFormField } from "./runs-api";
import { inputsComeFirst, summaryIsEmpty, type StartSummary } from "./start-run-checks";

/**
 * The start dialog's last step: what the run is sent (its name, the fields
 * given a value, the free text and the files), with the notices that still
 * apply. With no input it says so: a warning when the flow takes input (the
 * run can still start), else that all is ready. Its heading takes focus when
 * the step opens, so a screen reader reads from there.
 */
export function StartRunSummary({
  summary,
  showFieldUsage = true,
  jsonSteps,
  takesInput,
  headingRef,
  notices
}: {
  summary: StartSummary;
  /** Omit step references when the reviewed contract has changed. */
  showFieldUsage?: boolean;
  jsonSteps?: RunContract["json_input_steps"];
  /** Whether the flow reads anything given at the start. */
  takesInput: boolean;
  headingRef: Ref<HTMLHeadingElement>;
  notices: ReactNode;
}) {
  const t = useTranslations();
  const headingId = useId();
  // The run's name is no material for it.
  const filled =
    !!summary.structured ||
    summary.fields.length > 0 ||
    summary.freeText !== null ||
    summary.files.length > 0;
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-4 pt-1">
      <h3
        id={headingId}
        ref={headingRef}
        tabIndex={-1}
        className="text-ax-text focus-visible:outline-ring m-0 scroll-mt-1 text-base font-semibold focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        {t("flow_runs_summary_title")}
      </h3>
      {filled ? null : (
        <Banner
          status={takesInput ? "warning" : "success"}
          title={t(takesInput ? "flow_runs_start_no_input_title" : "flow_runs_start_ready_title")}
          description={takesInput ? t("flow_runs_start_no_input_body") : undefined}
          collapsible={false}
        />
      )}
      {notices}
      <RunInputDetails summary={summary} showFieldUsage={showFieldUsage} jsonSteps={jsonSteps} />
      {showFieldUsage &&
      (jsonSteps?.length ||
        summary.fields.some(({ field }) => field.used_by_steps !== undefined)) ? (
        <Text type="supporting" display="block" textWrap="wrap">
          {t("flow_runs_summary_direct_only")}
        </Text>
      ) : null}
    </section>
  );
}

function FieldUsage({ field }: { field: Pick<RunFormField, "used_by_steps" | "request_steps"> }) {
  const t = useTranslations();
  const format = useFormatter();
  const used = field.used_by_steps ?? [];
  const requests = field.request_steps ?? [];
  if (!used.length && !requests.length) return null;

  // Published orders are unique and ascending. Keep pairs explicit and condense longer runs.
  function stepList(orders: number[]) {
    const parts: string[] = [];
    for (let i = 0; i < orders.length; i++) {
      const first = orders[i]!;
      let last = first;
      while (orders[i + 1] === last + 1) {
        i++;
        last++;
      }
      if (last > first + 1) parts.push(t("flow_runs_summary_step_range", { first, last }));
      else if (last > first) parts.push(String(first), String(last));
      else parts.push(String(first));
    }
    return format.list(parts);
  }

  // Request steps are a subset of direct uses. When identical, the more specific line suffices.
  return (
    <>
      {used.length > requests.length && (
        <Text type="supporting" display="block" textWrap="wrap">
          {t("flow_runs_summary_used_by_steps", {
            steps: stepList(used),
            count: used.length
          })}
        </Text>
      )}
      {requests.length > 0 && (
        <Text type="supporting" display="block" textWrap="wrap">
          {t("flow_runs_summary_request_steps", {
            steps: stepList(requests),
            count: requests.length
          })}
        </Text>
      )}
    </>
  );
}

export function RunInputDetails({
  summary,
  showFieldUsage = false,
  jsonSteps
}: {
  summary: StartSummary;
  showFieldUsage?: boolean;
  jsonSteps?: RunContract["json_input_steps"];
}) {
  const t = useTranslations();
  const locale = useLocale();
  if (summaryIsEmpty(summary)) return null;
  // In the form's order: files first where the form shows them first.
  const structured = Object.entries(summary.structured ?? {});
  // The contract identifies readers of JSON collectively, not by key.
  const jsonUsage =
    showFieldUsage && jsonSteps?.length ? (
      <FieldUsage
        field={{
          used_by_steps: jsonSteps.map((step) => step.step_order),
          request_steps: jsonSteps.filter((step) => step.in_request).map((step) => step.step_order)
        }}
      />
    ) : null;
  const filesFirst = inputsComeFirst(
    summary.files.map(({ input }) => input),
    summary.fields.map(({ field }) => field),
    !!summary.structured || !!summary.freeText
  );
  const files = summary.files.map(({ input, files: stored, singleRecording }) => (
    <MetadataListItem key={input.step_id} label={inputLabel(input, t, summary.multipleFileInputs)}>
      {stored.length > 1 && (
        <p className="text-ax-text-secondary m-0 mb-1 text-sm">
          {t(
            input.input_format !== "audio"
              ? "flow_runs_summary_documents"
              : singleRecording
                ? "flow_runs_summary_parts"
                : "flow_runs_summary_separate",
            { count: stored.length }
          )}
        </p>
      )}
      <ol className="m-0 flex list-none flex-col gap-1 p-0">
        {stored.map((file, index) => (
          <li key={file.key} className="flex items-baseline gap-2">
            {stored.length > 1 && (
              <span className="text-ax-text-secondary shrink-0 text-xs tabular-nums">
                {index + 1}.
              </span>
            )}
            <span className="min-w-0 flex-1 wrap-anywhere">
              {file.name}
              {file.missingText && (
                <Text type="supporting" display="block">
                  {t("flow_runs_document_text_missing_still_included")}
                </Text>
              )}
              {file.sameFileAsStep !== undefined && (
                <Text type="supporting" display="block">
                  {t("flow_runs_summary_shared_file", { step: file.sameFileAsStep })}
                </Text>
              )}
            </span>
            <span className="text-ax-text-secondary shrink-0 text-xs tabular-nums">
              {formatBytes(file.size, locale)}
            </span>
          </li>
        ))}
      </ol>
    </MetadataListItem>
  ));
  return (
    <MetadataList label={{ position: "top" }}>
      {summary.runLabel ? (
        <MetadataListItem label={t("flow_run_extras_run_label")}>
          <span className="break-words">{summary.runLabel}</span>
        </MetadataListItem>
      ) : null}
      {filesFirst ? files : null}
      {summary.fields.map(({ field, value }) => (
        <MetadataListItem key={field.name} label={fieldLabel(field)}>
          {Array.isArray(value) ? (
            <ul className="m-0 list-disc space-y-1 ps-4 wrap-anywhere">
              {value.map((item, index) => (
                <li key={index}>{item}</li>
              ))}
            </ul>
          ) : (
            <span className="wrap-anywhere">
              {field.type === "date"
                ? formatCalendarDate(value, locale, { dateStyle: "long" })
                : value}
            </span>
          )}
          {showFieldUsage && <FieldUsage field={field} />}
        </MetadataListItem>
      ))}
      {structured.map(([name, value]) => (
        <MetadataListItem
          key={name}
          label={
            structured.length > 1 ? t("flow_runs_json_named", { name }) : t("flow_runs_json_label")
          }
        >
          <StructuredPreview value={value} />
          {structured.length === 1 && jsonUsage}
        </MetadataListItem>
      ))}
      {structured.length > 1 && jsonUsage && (
        <MetadataListItem label={t("flow_runs_json_steps_either")}>{jsonUsage}</MetadataListItem>
      )}
      {summary.freeText ? (
        <MetadataListItem label={t("flow_runs_free_text")}>
          <span className="break-words whitespace-pre-wrap">{summary.freeText}</span>
        </MetadataListItem>
      ) : null}
      {filesFirst ? null : files}
      {summary.speakers && (
        <MetadataListItem label={t("flow_runs_speaker_labels")}>
          {summary.speakers.enabled
            ? summary.speakers.max != null
              ? t("flow_runs_summary_speaker_limit", { count: summary.speakers.max })
              : t("yes")
            : t("no")}
        </MetadataListItem>
      )}
    </MetadataList>
  );
}
