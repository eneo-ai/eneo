import { EneoApiError, getErrorMessage } from "@/lib/api/errors";
import { formatBytes } from "@/lib/format";
import type { InputBudget } from "./run-contract";
import type { RunCreateRequest, RunError } from "./runs-api";

/** next-intl's translator, as far as these messages use it. */
export type Translator = {
  (key: string, values?: Record<string, string | number>): string;
  has: (key: string) => boolean;
};

/** The catalog's sentence for a flow error code (`flow_error_<code>`), when it has one. */
export function flowErrorText(code: string | null | undefined, t: Translator): string | null {
  if (!code) return null;
  const key = `flow_error_${code}`;
  return t.has(key) ? t(key) : null;
}

/** A step warning's text: its own where it has one, and a warning can share an error's code. */
export function stepWarningText(code: string, t: Translator): string | null {
  const key = `flow_step_warning_${code}`;
  return t.has(key) ? t(key) : flowErrorText(code, t);
}

/** Reasons whose sentence names the template field, and those that also name the step it reads. */
const FIELD_REASONS = new Set([
  "unbound",
  "unknown_source",
  "source_failed",
  "missing_value",
  "not_text"
]);
const STEP_REASONS = new Set(["source_failed", "missing_value", "not_text"]);
const DOCUMENT_REASONS = new Set([
  "too_large",
  "invalid_template",
  "template_missing",
  "render_refused",
  "runtime_unavailable"
]);

/**
 * Where a Word template fill failed and what to do, from the run error's
 * `details.template_fill`: the field, the step it reads and the reason.
 */
function templateFillText(fill: unknown, t: Translator): string | null {
  if (!fill || typeof fill !== "object") return null;
  const { reason, field, source_step } = fill as Record<string, unknown>;
  if (typeof reason !== "string") return null;
  if (DOCUMENT_REASONS.has(reason)) return t(`flow_run_template_fill_${reason}`);
  if (!FIELD_REASONS.has(reason) || typeof field !== "string" || !field) return null;
  if (!STEP_REASONS.has(reason)) return t(`flow_run_template_fill_${reason}`, { field });
  if (typeof source_step === "number") {
    return t(`flow_run_template_fill_${reason}`, { field, step: source_step });
  }
  return reason === "source_failed"
    ? null
    : t(`flow_run_template_fill_${reason}_no_step`, { field });
}

/** The service and status an HTTP step was answered with (never the path, which can hold a case number). */
function httpStatusText(facts: Record<string, unknown>, t: Translator): string | null {
  const { http_status: status, http_host: host } = facts;
  if (typeof status !== "number" || typeof host !== "string" || !host) return null;
  const key =
    status === 401 || status === 403
      ? "flow_run_http_refused"
      : status === 404
        ? "flow_run_http_not_found"
        : "flow_run_http_status";
  return t(key, { host, status });
}

/** Refusals a space's administrator can lift: the tool or its server was turned off in the space. */
const SPACE_REFUSALS = new Set(["server_not_in_space", "tool_switched_off_in_space"]);

/** Why a step's tool was refused, in the editor's words, and who can turn it on again. */
function toolRefusalText(refusal: string, t: Translator): string {
  const key = `flow_step_editor_tool_refusal_${refusal}`;
  const reason = t.has(key) ? t(key) : t("flow_step_editor_tool_refusal_other");
  return SPACE_REFUSALS.has(refusal)
    ? `${reason} ${t("flow_run_tool_refused_ask_space_admin")}`
    : reason;
}

/** A sentence the special codes need from their `context` or `details`. */
function contextualText(
  code: string | null | undefined,
  facts: Record<string, unknown>,
  t: Translator
): string | null {
  if (code === "flow_run_retry_prefix_unsupported" && facts.reason === "tool_call_possible") {
    return t("flow_runs_retry_tool_unknown");
  }
  // A PDF refused because the server's text extraction was busy is a valid
  // file: the guidance is to wait and upload it again, not to split it.
  if (code === "flow_run_upload_pdf_exceeds_limit" && facts.reason === "extraction_capacity") {
    return t("flow_runs_refusal_pdf_extraction_busy");
  }
  if (code === "typed_io_contract_violation") {
    const violation = facts.contract_violation;
    // Run details carry a typed violation. A rejected edit can instead
    // have the side directly in its context. Older errors may have neither.
    const side =
      violation && typeof violation === "object" && "side" in violation
        ? violation.side
        : facts.contract_side;
    if (side === "input") return t("flow_run_contract_input");
    if (side === "output") return t("flow_run_contract_output");
  }
  if (code === "typed_io_template_render_failed") return templateFillText(facts.template_fill, t);
  if (code === "typed_io_http_non_success") return httpStatusText(facts, t);
  if (code === "typed_io_tool_not_allowed" && typeof facts.tool_refusal === "string") {
    return toolRefusalText(facts.tool_refusal, t);
  }
  if (code === "typed_io_speaker_service_unavailable") {
    if (facts.speaker_service_gap === "not_chosen") return t("flow_runs_speakers_not_chosen");
    if (facts.speaker_service_gap === "picked_unavailable") {
      return t("flow_runs_speakers_picked_unavailable");
    }
  }
  return null;
}

/**
 * A refused run request as a sentence the person can act on: the flow
 * catalog's text for the refusal's `code`, else the platform's text for its
 * error number, else the request's own message. The flow page's refusal
 * texts (`flow-refusals.ts`) cover the definition; these cover runs.
 */
export function refusalText(error: unknown, t: Translator): string {
  if (!(error instanceof EneoApiError)) return getErrorMessage(error, t);
  return (
    contextualText(error.reason, error.context ?? {}, t) ??
    flowErrorText(error.reason, t) ??
    getErrorMessage(error, t)
  );
}

function byteCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export type InputLimit = { budget: InputBudget; countedFileIds?: ReadonlySet<string> };

/** Only the server knows the size of the extracted text and the stored files. */
export function inputSizeRefusal(
  error: EneoApiError,
  t: Translator,
  locale: string,
  answers?: RunCreateRequest["input_payload_json"]
): ({ message: string } & InputLimit) | null {
  const { kind, file_group, measured, ceiling, max_inline_text_bytes, counted_file_ids } =
    error.context ?? {};
  if (error.reason === "flow_run_input_payload_too_large" && byteCount(max_inline_text_bytes)) {
    return {
      budget: "answers",
      message: t("flow_runs_limit_answers", { limit: formatBytes(max_inline_text_bytes, locale) })
    };
  }
  if (
    error.reason !== "flow_run_input_exceeds_limit" ||
    (kind !== "binary" && kind !== "inline_text") ||
    !byteCount(measured) ||
    !byteCount(ceiling) ||
    measured <= ceiling
  )
    return null;

  const budget =
    kind === "binary" && (file_group === "audio" || file_group === "other") ? file_group : kind;
  const size = formatBytes(measured, locale);
  const limit = formatBytes(ceiling, locale);
  const countedFileIds =
    Array.isArray(counted_file_ids) && counted_file_ids.every((id) => typeof id === "string")
      ? new Set(counted_file_ids)
      : undefined;
  if (budget === "inline_text" && countedFileIds?.size === 0)
    return { budget: "answers", message: t("flow_runs_limit_answers", { limit }) };
  // Two rounded values can look identical when the upload is just over the limit.
  const amounts =
    size === limit
      ? {
          measured: measured.toLocaleString(locale) + " B",
          limit: ceiling.toLocaleString(locale) + " B"
        }
      : { measured: size, limit };
  const filesOnly = budget === "inline_text" && Object.keys(answers ?? {}).length === 0;
  const message = t(
    filesOnly ? "flow_runs_limit_document_text" : `flow_runs_limit_${budget}`,
    amounts
  );
  return { budget, message, countedFileIds };
}

/** Whether a refusal was about a revision someone else moved on (reload and try again). */
export function isStaleRefusal(error: unknown): boolean {
  return (
    error instanceof EneoApiError &&
    (error.reason === "flow_run_stale_version" ||
      error.reason === "flow_review_stale_revision" ||
      error.reason === "flow_transcript_corrections_stale_revision")
  );
}

/**
 * The catalog's sentence for a run's terminal error, refined by the facts
 * its `details` carry, or null when the catalog has none for its code.
 */
export function runErrorCatalogText(
  error: Pick<RunError, "code" | "details">,
  t: Translator
): string | null {
  return (
    contextualText(error.code, (error.details ?? {}) as Record<string, unknown>, t) ??
    flowErrorText(error.code, t)
  );
}

/**
 * A run's terminal error as a sentence: the catalog's text for its typed
 * `code`, refined by the facts its `details` carry. The run's own `message`
 * is technical detail for support, never the sentence shown.
 */
export function runErrorText(error: Pick<RunError, "code" | "details">, t: Translator): string {
  return runErrorCatalogText(error, t) ?? t("flow_runs_error_unknown");
}
