import { Button } from "@astryxdesign/core/Button";
import { Banner } from "@astryxdesign/core/Banner";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DropdownMenu } from "@astryxdesign/core/DropdownMenu";
import { FileInput } from "@astryxdesign/core/FileInput";
import { HStack } from "@astryxdesign/core/HStack";
import { IconButton } from "@astryxdesign/core/IconButton";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import { ArrowDown, ArrowUp, CircleAlert, CircleCheck, Download, RotateCw, X } from "lucide-react";
import { Fragment, useId, useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { runChoicePresentation } from "./run-choices";
import { saveUrl, signedFileUrl, toastDownloadError } from "@/features/files/signed-file-url";
import { browserApi } from "@/lib/api/browser";
import { formatBytes } from "@/lib/format";
import { useFocusRescue } from "@/lib/focus-rescue";
import { HANDHELD_QUERY } from "@/lib/hooks/use-media-match";
import { UploadRetryHint } from "./recording/upload-retry-hint";
import {
  documentTextIssue,
  uploadCapacity,
  matchesUpload,
  type InputProblem,
  type UploadEntry,
  type excludedRecordingParts
} from "./run-contract";
import { inputLimitsText } from "./run-format";
import type { RuntimeInput } from "./runs-api";

/** The id of the element around a step's files, for "go to the problem". */
export function inputAnchorId(formId: string, stepId: string): string {
  return `${formId}-input-${stepId}`;
}

/** The id of the element around a step's file field, for "go to the problem" with the files. */
export function inputFileAnchorId(formId: string, stepId: string): string {
  return `${inputAnchorId(formId, stepId)}-files`;
}

/** The affected document can be far below the picker in a long list. */
export function focusDocumentProblem(formId: string, stepId: string): boolean {
  const row = document
    .getElementById(inputAnchorId(formId, stepId))
    ?.querySelector<HTMLElement>("[data-document-error]");
  if (!row) return false;
  row.focus({ preventScroll: true });
  row.scrollIntoView?.({ block: "center" });
  return document.activeElement === row;
}

export function inputLabel(
  input: RuntimeInput,
  t: ReturnType<typeof useTranslations>,
  showStep: boolean
): string {
  const label = input.label?.trim();
  const order = input.step_order;
  if (!label) return t("flow_runs_input_label_unnamed", { order });
  return showStep ? t("flow_runs_input_label_step", { order, label }) : label;
}

// Only call a file a replacement while the earlier, usable file is still selected.
function refusedReplacement(input: RuntimeInput, entries: readonly UploadEntry[]) {
  if (input.max_files !== 1 || input.input_format === "audio" || entries.length !== 2)
    return undefined;
  const kept = entries.some(
    (entry) =>
      (entry.state === "done" || entry.state === "uploading") &&
      matchesUpload(entry, input) &&
      documentTextIssue(input, entry) !== "error"
  );
  return kept ? entries.find((entry) => entry.refused) : undefined;
}

export function inputProblemText(
  input: RuntimeInput,
  problem: InputProblem,
  t: ReturnType<typeof useTranslations>,
  showStep: boolean,
  entries: readonly UploadEntry[] = []
): string {
  const label = inputLabel(input, t, showStep);
  if (
    (problem === "document_text" || problem === "refused" || problem === "changed") &&
    refusedReplacement(input, entries)
  )
    return t("flow_runs_document_kept");
  switch (problem) {
    case "changed":
      return t("flow_runs_input_changed", { input: label });
    case "checking":
      return t("flow_runs_input_checking", { input: label });
    case "refused":
      return t("flow_runs_input_refused", { input: label });
    case "required":
      return input.label?.trim()
        ? t("flow_runs_input_required", { input: label })
        : t("flow_runs_input_required_step", { step: input.step_order });
    case "document_text": {
      const hasUsableFile = entries.some(
        (entry) => entry.state === "done" && documentTextIssue(input, entry) !== "error"
      );
      if (input.max_files === 1 && input.required && !hasUsableFile)
        return t("flow_runs_document_replace");
      const count = entries.filter((entry) => documentTextIssue(input, entry) === "error").length;
      return input.required && !hasUsableFile
        ? t("flow_runs_document_fix_required", { count })
        : t("flow_runs_document_fix", { count });
    }
    case "too_many":
      return t("flow_runs_input_too_many", { input: label, count: input.max_files ?? 0 });
    case "uploading":
      return t("flow_runs_input_uploading", { input: label });
    case "failed":
      return t("flow_runs_input_failed", { input: label });
  }
}

/** Hands a file the form keeps to the person, as a download. */
export function saveFile(file: File) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = file.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** A new publication can remove an audio input. The tab may hold its only copy. */
export function ExcludedRecordings({
  parts,
  fileOf
}: {
  parts: ReturnType<typeof excludedRecordingParts>;
  fileOf: (key: string) => File | null;
}) {
  const t = useTranslations();
  if (!parts.length) return null;
  return (
    <Banner
      status="warning"
      title={t("flow_runs_recording_excluded")}
      description={t("flow_runs_recording_save_now")}
      collapsible={false}
    >
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {parts.map(({ key, name }) => (
          <li key={key} className="flex items-center justify-between gap-2">
            <span className="min-w-0 break-words">{name}</span>
            <IconButton
              label={t("flow_transcript_upload_save", { name })}
              icon={<Download aria-hidden="true" />}
              variant="ghost"
              onClick={() => {
                const file = fileOf(key);
                if (file) saveFile(file);
                else toastDownloadError(null, t);
              }}
            />
          </li>
        ))}
      </ul>
    </Banner>
  );
}

/**
 * Hands a file the form uploaded to the person, to check it: the core signs a
 * short-lived link for the file's owner, used by a run or not.
 */
async function downloadUploaded(
  fileId: string,
  name: string,
  t: ReturnType<typeof useTranslations>
) {
  try {
    saveUrl(await signedFileUrl(browserApi, fileId, "attachment"), name);
  } catch (error) {
    toastDownloadError(error, t);
  }
}

function UploadRow({
  entry,
  isReplacement,
  issue,
  recordingFull,
  order,
  onRemove,
  onRetry,
  retryBlock,
  onSave,
  onDownload
}: {
  entry: UploadEntry;
  isReplacement: boolean;
  issue: ReturnType<typeof documentTextIssue>;
  recordingFull: boolean;
  order?: { position: number; total: number; move: (delta: number) => void };
  onRemove: () => void;
  onRetry: (() => void) | null;
  retryBlock: "checking" | "full" | "recording" | null;
  onSave: (() => void) | null;
  onDownload: (() => void) | null;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const fileNameId = useId();
  const percent = Math.round((entry.progress ?? 0) * 100);
  const canMove = order && !entry.recording;
  const retryMessage =
    retryBlock === "recording"
      ? t("flow_runs_recording_reserved")
      : retryBlock === "checking"
        ? t("flow_runs_retry_checking")
        : retryBlock === "full"
          ? t("flow_runs_retry_full")
          : undefined;
  return (
    <li
      data-document-error={issue === "error" ? "" : undefined}
      tabIndex={issue === "error" ? -1 : undefined}
      className="border-ax-border focus-visible:outline-ring grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-3 gap-y-1 border-t py-2 first:border-t-0 focus-visible:outline-2 focus-visible:outline-offset-2 @md:grid-cols-[auto_minmax(0,1fr)_auto]"
    >
      <span className="mt-0.5 w-4" aria-hidden="true">
        {issue ? (
          <CircleAlert
            className={issue === "error" ? "text-ax-error size-4" : "text-ax-warning size-4"}
          />
        ) : entry.state === "done" ? (
          <CircleCheck className="text-ax-success size-4" />
        ) : entry.state === "failed" ? (
          <CircleAlert className="text-ax-error size-4" />
        ) : null}
      </span>
      <span className="flex min-w-0 flex-col gap-1 wrap-anywhere">
        <span id={fileNameId} className="text-ax-text text-sm">
          {order && (
            <span className="text-ax-text-secondary tabular-nums">{order.position}.&nbsp;</span>
          )}
          {entry.name}
        </span>
        <span className="text-ax-text-secondary text-xs">
          {entry.state === "checking"
            ? t(recordingFull ? "flow_runs_waiting_for_recording" : "flow_runs_checking_audio")
            : entry.state === "uploading"
              ? percent === 100
                ? t("flow_runs_upload_processing")
                : t("flow_runs_upload_progress", { percent, size: formatBytes(entry.size, locale) })
              : entry.state === "done"
                ? t("flow_runs_upload_done", { size: formatBytes(entry.size, locale) })
                : null}
        </span>
        {issue && (
          <span className={issue === "error" ? "text-ax-error text-sm" : "text-ax-text text-sm"}>
            {t(
              isReplacement
                ? "flow_runs_document_replacement_refused"
                : issue === "error"
                  ? "flow_runs_document_needs_text"
                  : "flow_runs_document_text_missing_still_included"
            )}
          </span>
        )}
        {entry.state === "uploading" ? (
          <ProgressBar
            label={t("flow_runs_upload_progress_label", { name: entry.name })}
            isLabelHidden
            value={percent}
            max={100}
          />
        ) : null}
        {entry.state === "failed" && entry.problem ? (
          <span className="text-ax-error text-xs">{retryMessage ?? entry.problem}</span>
        ) : null}
        {entry.state === "failed" &&
        entry.retryable &&
        entry.recording &&
        entry.nextRetryAt !== undefined ? (
          <span className="text-ax-text-secondary text-xs">
            <UploadRetryHint nextRetryAt={entry.nextRetryAt} />
          </span>
        ) : null}
      </span>
      <HStack align="center" justify="end" gap={2} wrap="wrap" className="@max-md:col-span-full">
        {canMove && (
          <HStack gap={2} className="me-auto @md:me-2">
            <IconButton
              label={t("flow_runs_file_earlier", { name: entry.name, position: order.position })}
              icon={<ArrowUp aria-hidden="true" />}
              variant="ghost"
              size="sm"
              isDisabled={order.position === 1}
              onClick={() => order.move(-1)}
            />
            <IconButton
              label={t("flow_runs_file_later", { name: entry.name, position: order.position })}
              icon={<ArrowDown aria-hidden="true" />}
              variant="ghost"
              size="sm"
              isDisabled={order.position === order.total}
              onClick={() => order.move(1)}
            />
          </HStack>
        )}
        {onRetry ? (
          <IconButton
            label={t("flow_transcript_upload_retry", { name: entry.name })}
            tooltip={retryMessage}
            isDisabled={!!retryBlock}
            icon={<RotateCw aria-hidden="true" />}
            variant="ghost"
            size="sm"
            onClick={onRetry}
          />
        ) : null}
        {onSave ? (
          <IconButton
            label={t("flow_transcript_upload_save", { name: entry.name })}
            icon={<Download aria-hidden="true" />}
            variant="ghost"
            size="sm"
            onClick={onSave}
          />
        ) : null}
        {onDownload ? (
          <IconButton
            label={t("flow_runs_file_download", { name: entry.name })}
            icon={<Download aria-hidden="true" />}
            variant="ghost"
            size="sm"
            onClick={onDownload}
          />
        ) : null}
        {isReplacement ? (
          <Button
            label={t("flow_runs_document_remove_refused")}
            aria-describedby={fileNameId}
            size="sm"
            onClick={onRemove}
          />
        ) : (
          <IconButton
            label={
              entry.state === "uploading"
                ? t("flow_runs_upload_stop", { name: entry.name })
                : t("flow_runs_upload_remove", { name: entry.name })
            }
            icon={<X aria-hidden="true" />}
            variant="ghost"
            size="sm"
            onClick={onRemove}
          />
        )}
      </HStack>
    </li>
  );
}

/**
 * The files one step takes: a drop zone with "Välj filer", what the step
 * accepts, and each picked file with its upload state and a way to take it
 * off. A step whose audio files may be the parts of one recording offers
 * that choice once it has more than one. On a phone the recorder comes above
 * the file field, which is a compact field.
 */
export function RunFileInput({
  formId,
  input,
  showStep = false,
  showUploadHint = false,
  entries,
  reserved = 0,
  message,
  waitMessage,
  onAdd,
  onMove,
  reuseOptions,
  onReuse,
  onRemove,
  onRetry,
  fileOf,
  singleRecording,
  recorder
}: {
  formId: string;
  input: RuntimeInput;
  showStep?: boolean;
  showUploadHint?: boolean;
  entries: readonly UploadEntry[];
  reserved?: number;
  message: string | null;
  waitMessage?: string;
  onAdd: (files: File[]) => void;
  onMove?: (key: string, delta: number) => void;
  reuseOptions?: { source: RuntimeInput; entry: UploadEntry; position: number }[];
  onReuse?: (entry: UploadEntry) => void;
  onRemove: (key: string) => void;
  /** Sends a failed file again. */
  onRetry?: (key: string) => void;
  /** The file the form keeps for an entry, which the person may save. */
  fileOf?: (key: string) => File | null;
  singleRecording: { offered: boolean; value: boolean; onChange: (value: boolean) => void };
  /** Records the step's audio instead of picking files. */
  recorder?: React.ReactNode;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const coarse = useMediaQuery("(pointer: coarse)");
  // A phone held in a hand: the microphone is the way in a phone has and a desktop lacks, so
  // recording comes first, and a picked file is a field, not a drop zone with nothing to drop.
  const handheld = useMediaQuery(HANDHELD_QUERY);
  const label = inputLabel(input, t, showStep);
  const limits = inputLimitsText(input, t, locale);
  const description = [
    input.description?.trim(),
    showUploadHint && t("flow_runs_attachments_hint"),
    input.requires_text_per_document && t("flow_runs_document_required_hint"),
    limits
  ]
    .filter(Boolean)
    .join(" ");
  const multiple = input.max_files == null || input.max_files > 1;
  // A pick with no file the step takes: the field's own sentence (the wrong type or size, by
  // name) says more than the form's earlier one, which would otherwise cover it.
  const [pickRejected, setPickRejected] = useState(false);
  const { counted, retryBlock, remaining } = uploadCapacity(input, entries, reserved);
  const recordingFull = reserved > 0 && remaining <= 0;
  const replacement = refusedReplacement(input, entries);
  const ready = entries.filter((entry) => entry.state === "done").length;
  const canOrder =
    entries.length > 1 && entries.length === ready && entries.some((entry) => !entry.recording);
  // A removed row takes its button with it: focus goes back to the field, not to the page.
  const rescue = useFocusRescue();
  const fieldControl = () =>
    document
      .getElementById(inputFileAnchorId(formId, input.step_id))
      ?.querySelector<HTMLElement>("button") ?? null; // The field's trigger is its first button.

  const fileField = (
    <div key="files" id={inputFileAnchorId(formId, input.step_id)}>
      <FileInput
        label={label}
        description={description || undefined}
        value={null}
        onChange={(files) => {
          const picked = Array.isArray(files) ? files : files ? [files] : [];
          setPickRejected(picked.length === 0);
          if (picked.length > 0) onAdd(picked);
        }}
        accept={(input.accepted_mimetypes ?? []).join(",") || undefined}
        isMultiple={multiple}
        isDisabled={recordingFull}
        disabledMessage={recordingFull ? t("flow_runs_recording_reserved") : undefined}
        mode={handheld ? "input" : "dropzone"}
        placeholder={
          // A touch screen has nothing to drag a file from.
          multiple
            ? t(coarse ? "flow_runs_input_choose_files_touch" : "flow_runs_input_choose_files")
            : t(coarse ? "flow_runs_input_choose_file_touch" : "flow_runs_input_choose_file")
        }
        status={message && !pickRejected ? { type: "error", message } : undefined}
        statusVariant="detached"
        width="100%"
        {...(input.required ? { isRequired: true } : { isOptional: true })}
      />
      {waitMessage ? <p className="text-ax-text m-0 mt-2 text-sm">{waitMessage}</p> : null}
    </div>
  );
  // Keyed: where a phone's width crosses 768 px (a tablet's split view) the recorder moves and
  // does not end a recording.
  const recording = recorder ? <Fragment key="recorder">{recorder}</Fragment> : null;

  return (
    <div
      id={inputAnchorId(formId, input.step_id)}
      role="group"
      aria-label={label}
      className="flex flex-col gap-2"
    >
      {/* Recording and the file field are two ways in: the form's own spacing between them. */}
      <div className="flex flex-col gap-5">
        {handheld ? [recording, fileField] : [fileField, recording]}
      </div>
      {onReuse && reuseOptions?.length ? (
        <div>
          <DropdownMenu
            presentation={runChoicePresentation}
            button={{ label: t("flow_runs_reuse_upload"), size: "sm", variant: "ghost" }}
            items={reuseOptions.map(({ entry, source, position }) => ({
              label: entry.name,
              description: t("flow_runs_reuse_from", {
                input: inputLabel(source, t, true),
                position
              }),
              onClick: () => {
                rescue(fieldControl);
                onReuse(entry);
              }
            }))}
          />
        </div>
      ) : null}
      {counted > 1 && ready < counted ? (
        <p className="text-ax-text-secondary m-0 text-xs tabular-nums">
          {t("flow_runs_ready_files", { ready, count: counted })}
        </p>
      ) : null}
      {/* Only near the limit: "1 av 1000" says nothing. As the limit counts: a failed row holds no place. */}
      {input.max_files != null && input.max_files > 1 && counted >= input.max_files * 0.8 ? (
        <p className="text-ax-text-secondary m-0 text-xs tabular-nums">
          {t("flow_runs_start_files_count", { count: counted, max: input.max_files })}
        </p>
      ) : null}
      {entries.length > 0 ? (
        <ul
          aria-label={t("flow_runs_input_files_label", { input: label })}
          className="@container m-0 p-0"
        >
          {entries.map((entry, index) => (
            <UploadRow
              key={entry.key}
              entry={entry}
              isReplacement={entry === replacement}
              issue={documentTextIssue(input, entry)}
              recordingFull={recordingFull}
              order={
                canOrder && onMove
                  ? {
                      position: index + 1,
                      total: entries.length,
                      move: (delta) => onMove(entry.key, delta)
                    }
                  : undefined
              }
              onRemove={() => {
                rescue(fieldControl);
                onRemove(entry.key);
              }}
              retryBlock={entry.state === "failed" && entry.retryable ? retryBlock(entry) : null}
              onRetry={
                entry.state === "failed" &&
                entry.retryable &&
                onRetry &&
                matchesUpload(entry, input)
                  ? () => {
                      rescue(fieldControl);
                      onRetry(entry.key);
                    }
                  : null
              }
              onSave={
                entry.recording && fileOf
                  ? () => {
                      const file = fileOf(entry.key);
                      if (file) saveFile(file);
                    }
                  : null
              }
              onDownload={
                // A recorded part is saved from the form's own copy (onSave).
                entry.state === "done" && entry.fileId && !entry.recording
                  ? () => void downloadUploaded(entry.fileId as string, entry.name, t)
                  : null
              }
            />
          ))}
        </ul>
      ) : null}
      {singleRecording.offered ? (
        <CheckboxInput
          label={t("flow_runs_single_recording")}
          description={t("flow_runs_single_recording_hint")}
          value={singleRecording.value}
          onChange={singleRecording.onChange}
        />
      ) : null}
    </div>
  );
}
