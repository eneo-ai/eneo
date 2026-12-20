import { formatBytes } from "@/lib/format";
import { tokenTotal } from "./run-progress";
import type { RunStep, RuntimeInput } from "./runs-api";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/**
 * Names a person recognises for the file types a step takes; a type without
 * one keeps its MIME name. Several types share a name on purpose: a reader
 * picks a file by its ending, so "audio/mp4" and "audio/x-m4a" are both M4A.
 */
const TYPE_NAMES: Record<string, string> = {
  "application/pdf": "PDF",
  "application/msword": "Word (.doc)",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word (.docx)",
  "application/vnd.ms-excel": "Excel (.xls)",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "Excel (.xlsx)",
  "application/vnd.ms-powerpoint": "PowerPoint (.ppt)",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint (.pptx)",
  "text/csv": "CSV",
  "application/csv": "CSV",
  "text/plain": "TXT",
  "text/html": "HTML",
  "text/markdown": "Markdown",
  "application/json": "JSON",
  "application/xml": "XML",
  "text/xml": "XML",
  "image/png": "PNG",
  "image/jpeg": "JPEG",
  "image/gif": "GIF",
  "image/webp": "WebP",
  "audio/mpeg": "MP3",
  "audio/mp3": "MP3",
  "audio/wav": "WAV",
  "audio/x-wav": "WAV",
  "audio/wave": "WAV",
  "audio/vnd.wave": "WAV",
  "audio/ogg": "OGG",
  "audio/webm": "WebM",
  "audio/mp4": "M4A",
  "audio/x-m4a": "M4A",
  "video/mp4": "MP4",
  "video/webm": "WebM"
};

export function typeNames(mimetypes: readonly string[]): string[] {
  return [...new Set(mimetypes.map((type) => TYPE_NAMES[type.toLowerCase()] ?? type))];
}

/** The visible file and, for documents, whether the step found text in it. */
export type StepInputFile = {
  fileId: string;
  name: string | null;
  typeName: string | null;
  hasText?: boolean;
};

/**
 * The files a step received, in the order of `runtime_input_file_ids`, each
 * with the name and type the step result gives for it (none for a file the
 * core did not name).
 */
export function stepInputFiles(
  step: Pick<RunStep, "runtime_input_file_ids" | "runtime_input_files">,
  includeDocumentText = true
): StepInputFile[] {
  const files = step.runtime_input_files ?? [];
  const ids = step.runtime_input_file_ids ?? [];
  const named = new Map(files.map((file) => [file.file_id, file]));
  const unambiguous = named.size === files.length && new Set(ids).size === ids.length;
  return ids.map((fileId) => {
    const file = named.get(fileId);
    return {
      fileId,
      name: file?.name.trim() || null,
      typeName: file?.mimetype ? (typeNames([file.mimetype])[0] ?? null) : null,
      hasText:
        includeDocumentText && unambiguous && typeof file?.has_text === "boolean"
          ? file.has_text
          : undefined
    };
  });
}

export function inputLimitsText(input: RuntimeInput, t: Translate, locale: string): string {
  const parts: string[] = [];
  if (input.max_files != null)
    parts.push(t("flow_runs_input_limit_count", { count: input.max_files }));
  if (input.max_file_size_bytes != null) {
    parts.push(
      t("flow_runs_input_max_size", { size: formatBytes(input.max_file_size_bytes, locale) })
    );
  }
  if (input.max_duration_seconds != null) {
    const minutes = Math.floor(input.max_duration_seconds / 60);
    const seconds = input.max_duration_seconds % 60;
    const duration =
      seconds === 0
        ? t("flow_transcript_length_minutes", { minutes })
        : minutes > 0
          ? t("flow_runs_duration_minutes", { minutes, seconds })
          : t("flow_runs_duration_seconds", { seconds });
    parts.push(t("flow_runs_input_max_duration", { duration }));
  }
  const types = typeNames(input.accepted_mimetypes ?? []);
  if (types.length > 0) parts.push(types.join(", "));
  return parts.join(" · ");
}

/** A count of tokens in the reader's locale. */
export function formatCount(value: number, locale: string): string {
  return new Intl.NumberFormat(locale).format(value);
}

/** A step result and its individual attempts may have different coverage.
 * A missing count is unknown, even when the other count is zero. */
export function formatStepTokens(
  counts: { num_tokens_input?: number | null; num_tokens_output?: number | null },
  locale: string,
  t: Translate,
  missing: string | null
): string | null {
  const { num_tokens_input: input, num_tokens_output: output } = counts;
  const total = tokenTotal(input, output);
  if (total === null) return missing;
  const partial = input == null || output == null;
  if (total === 0 && (!partial || missing === null)) return null;
  const text = t("flow_run_journey_step_tokens", {
    total: formatCount(total, locale),
    input: input == null ? "–" : formatCount(input, locale),
    output: output == null ? "–" : formatCount(output, locale)
  });
  return partial ? `${text} ${t("flow_runs_usage_incomplete")}` : text;
}

/** A duration as "45 s", "12 min 5 s" or, from an hour, "3 h 39 min": seconds are noise there. */
export function formatSeconds(seconds: number, t: Translate): string {
  const whole = Math.max(0, Math.round(seconds));
  const minutes = Math.floor(whole / 60);
  const rest = whole % 60;
  if (minutes >= 60) {
    return t("flow_runs_duration_hours", {
      hours: Math.floor(minutes / 60),
      minutes: minutes % 60
    });
  }
  return minutes > 0
    ? t("flow_runs_duration_minutes", { minutes, seconds: rest })
    : t("flow_runs_duration_seconds", { seconds: rest });
}
