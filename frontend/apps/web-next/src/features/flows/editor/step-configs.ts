import type { components } from "@/lib/api/schema";

import {
  isJsonObject,
  objectOf,
  type FlowStep,
  type InputType,
  type JsonObject,
  type OutputMode,
  type ReviewPolicy,
  type StepConfig,
  type StepDeliverable
} from "./step-types";

/**
 * Readers and writers for the parts of a step's JSON configuration the editor
 * shows. Every writer starts from the stored object and changes only the keys
 * it owns, so settings the editor does not show (another mode's settings, a
 * key a newer core added) survive an edit. Ported from the reference editor
 * (apps/web `features/flows`), which is the behavioural reference.
 */

// ---------------------------------------------------------------------------
// Input bindings: the step's own text (`question`) and chosen results
// (`source_refs`). Together they are the step's "underlag" and replace what
// its input source would give.
// ---------------------------------------------------------------------------

export type SourceRef = {
  stepRef: string;
  output: "text" | "structured";
  fieldPath: string | null;
  /** The stored object, so keys the editor does not show (label, item_template) stay. */
  raw: JsonObject;
};

export type InputBindingsState =
  { status: "valid"; question: string; sourceRefs: SourceRef[] } | { status: "unsupported" };

const BINDING_KEYS = new Set(["question", "source_refs"]);
const STEP_REF = /^step_(\p{Decimal_Number}+)$/u;

export function readInputBindings(bindings: unknown): InputBindingsState {
  if (bindings === null || bindings === undefined) {
    return { status: "valid", question: "", sourceRefs: [] };
  }
  if (!isJsonObject(bindings)) return { status: "unsupported" };
  if (Object.keys(bindings).some((key) => !BINDING_KEYS.has(key))) {
    return { status: "unsupported" };
  }
  const question = bindings.question;
  if (question !== undefined && question !== null && typeof question !== "string") {
    return { status: "unsupported" };
  }
  const rawRefs = bindings.source_refs;
  if (rawRefs !== undefined && rawRefs !== null && !Array.isArray(rawRefs)) {
    return { status: "unsupported" };
  }
  const sourceRefs: SourceRef[] = [];
  for (const raw of (rawRefs as unknown[] | undefined) ?? []) {
    if (!isJsonObject(raw)) return { status: "unsupported" };
    const stepRef = typeof raw.step_ref === "string" ? raw.step_ref.trim() : "";
    const output = raw.output;
    if (!stepRef || (output !== "text" && output !== "structured")) {
      return { status: "unsupported" };
    }
    const fieldPath =
      typeof raw.field_path === "string" && raw.field_path.trim() ? raw.field_path.trim() : null;
    sourceRefs.push({ stepRef, output, fieldPath, raw });
  }
  return { status: "valid", question: typeof question === "string" ? question : "", sourceRefs };
}

/** The bindings for this question and these refs; null when both are empty. */
export function writeInputBindings(question: string, sourceRefs: SourceRef[]): JsonObject | null {
  const next: JsonObject = {};
  if (question.trim()) next.question = question;
  if (sourceRefs.length > 0) next.source_refs = sourceRefs.map((ref) => ref.raw);
  return Object.keys(next).length > 0 ? next : null;
}

export function sourceRefKey(ref: Pick<SourceRef, "stepRef" | "output" | "fieldPath">): string {
  return `${ref.stepRef}:${ref.output}:${ref.fieldPath ?? "*"}`;
}

export function newSourceRef(
  stepOrder: number,
  output: "text" | "structured",
  fieldPath: string | null
): SourceRef {
  const raw: JsonObject = { step_ref: `step_${stepOrder}`, output };
  if (fieldPath) raw.field_path = fieldPath;
  return { stepRef: `step_${stepOrder}`, output, fieldPath, raw };
}

// Unicode decimal digits occur in consecutive sets of ten, sometimes adjacent.
function decimalDigit(digit: string): string {
  const point = digit.codePointAt(0)!;
  let start = point;
  while (/\p{Decimal_Number}/u.test(String.fromCodePoint(start - 1))) start--;
  return String((point - start) % 10);
}

/** Like source_ref_step_order: a decimal order wins over a name, even with leading zeros. */
export function sourceRefStepOrder(
  ref: Pick<SourceRef, "stepRef">,
  ordered: readonly FlowStep[] = []
): number | null {
  const match = STEP_REF.exec(ref.stepRef);
  if (!match) {
    const named = ordered.find((step) => step.user_description?.trim() === ref.stepRef);
    return named?.step_order ?? null;
  }
  const digits = match[1]!.replace(/[^0-9]/gu, decimalDigit);
  // Python's default int conversion limit also counts leading zeros.
  if (digits.length > 4300) return null;
  const order = Number(digits);
  return Number.isSafeInteger(order) ? order : null;
}

/** True when the step has an underlag that replaces its input source. */
export function hasUnderlag(bindings: unknown): boolean {
  const state = readInputBindings(bindings);
  if (state.status !== "valid") return isJsonObject(bindings);
  return state.question.trim().length > 0 || state.sourceRefs.length > 0;
}

// ---------------------------------------------------------------------------
// Uploads when the flow runs: `input_config.runtime_input`.
// ---------------------------------------------------------------------------

export function uploadConflict(
  step: Pick<StepConfig, "input_source" | "input_type" | "input_config" | "input_bindings">
): "item_map" | "implicit_json" | null {
  const map = objectOf(step.input_config).item_map;
  if (map === true || (isJsonObject(map) && map.enabled !== false)) return "item_map";
  if (
    step.input_source === "previous_step" &&
    step.input_type === "json" &&
    !hasUnderlag(step.input_bindings)
  ) {
    return "implicit_json";
  }
  return null;
}

export type RuntimeInputFormat = "document" | "audio" | "file";

export type RuntimeInput = {
  enabled: boolean;
  required: boolean;
  maxFiles: number | null;
  inputFormat: RuntimeInputFormat;
  executionMode: "single_call" | "per_source";
  label: string;
  description: string;
  acceptedMimetypes: string[];
};

export const FILE_INPUT_TYPES: ReadonlySet<InputType> = new Set(["document", "file", "audio"]);

export function readRuntimeInput(inputConfig: unknown): RuntimeInput {
  const raw = isJsonObject(inputConfig) ? inputConfig.runtime_input : undefined;
  const value = raw === true ? { enabled: true } : isJsonObject(raw) ? raw : {};
  const format = value.input_format;
  return {
    enabled: value.enabled === true,
    required: value.required === true,
    maxFiles:
      typeof value.max_files === "number" && value.max_files > 0
        ? Math.floor(value.max_files)
        : null,
    inputFormat: format === "audio" || format === "file" ? format : "document",
    executionMode: value.execution_mode === "per_source" ? "per_source" : "single_call",
    label: typeof value.label === "string" ? value.label : "",
    description: typeof value.description === "string" ? value.description : "",
    acceptedMimetypes: Array.isArray(value.accepted_mimetypes_override)
      ? value.accepted_mimetypes_override.filter(
          (item): item is string => typeof item === "string" && item.trim().length > 0
        )
      : []
  };
}

function readsOnlyDocuments(inputType: InputType) {
  return inputType === "document" || inputType === "file";
}

/** Keep the author's choice for when the step goes back to reading all files together. */
export function readStepUpload(step: Pick<FlowStep, "input_type" | "input_config">) {
  const upload = readRuntimeInput(step.input_config);
  const requiredByMode =
    upload.enabled && upload.executionMode === "per_source" && readsOnlyDocuments(step.input_type);
  return { ...upload, requiredByMode, required: requiredByMode || upload.required };
}

/** Only the material of a text composition can read the documents without source headings. */
export function canReadDocumentText(
  step: Pick<FlowStep, "output_mode" | "input_config">,
  upload = readRuntimeInput(step.input_config)
) {
  return step.output_mode === "compose_text" && upload.enabled && upload.inputFormat === "document";
}

export type RuntimeInputChange = Partial<RuntimeInput>;

/**
 * `input_config` with its upload settings changed. File-based steps keep their
 * input type as the upload format; text and JSON steps can choose it. Turning uploads off keeps the stored label,
 * description and limits (with `enabled: false`), so turning them on again
 * brings them back.
 */
export function withRuntimeInput(
  inputConfig: unknown,
  inputType: InputType,
  change: RuntimeInputChange,
  previousInputType: InputType = inputType
): JsonObject {
  const config = objectOf(inputConfig);
  const stored = config.runtime_input;
  const runtime: JsonObject = stored === true ? { enabled: true } : objectOf(stored);
  if (change.enabled !== undefined) runtime.enabled = change.enabled;
  if (change.required !== undefined) runtime.required = change.required;
  if (change.maxFiles !== undefined) {
    if (change.maxFiles === null) delete runtime.max_files;
    else runtime.max_files = change.maxFiles;
  }
  for (const [key, value] of [
    ["label", change.label],
    ["description", change.description]
  ] as const) {
    if (value === undefined) continue;
    if (value.trim()) runtime[key] = value;
    else delete runtime[key];
  }
  if (change.executionMode !== undefined) runtime.execution_mode = change.executionMode;
  const format = FILE_INPUT_TYPES.has(inputType) ? inputType : change.inputFormat;
  if (format !== undefined) {
    // Document and file share their MIME list. Audio uses a different picker.
    const previousFormat = runtime.input_format ?? previousInputType;
    if ((format === "audio") !== (previousFormat === "audio")) {
      delete runtime.accepted_mimetypes_override;
    }
    runtime.input_format = format;
  }
  if (change.acceptedMimetypes !== undefined) {
    if (change.acceptedMimetypes.length === 0) delete runtime.accepted_mimetypes_override;
    else runtime.accepted_mimetypes_override = [...change.acceptedMimetypes];
  }
  if (runtime.enabled === undefined) runtime.enabled = false;
  if (runtime.required === undefined) runtime.required = false;
  config.runtime_input = runtime;
  return config;
}

// The per-source reader supplies these fields after the model returns the summary.
const EXTRACTION_WARNING = "pdf_text_likely_reversed";
const SOURCE_FIELDS = ["source_label", "source_file_id", "extraction_warnings"];

export function documentContract() {
  const properties = {
    summary: { type: "string" },
    source_label: { type: "string" },
    source_file_id: { type: "string" },
    extraction_warnings: {
      type: "array",
      items: { type: "string", enum: [EXTRACTION_WARNING] }
    }
  };
  return {
    type: "object",
    properties: {
      documents: {
        type: "array",
        items: { type: "object", properties, required: Object.keys(properties) }
      }
    },
    required: ["documents"]
  };
}

/** Check only the mapping shape. General JSON schema validation belongs to the core. */
function hasDocumentContract(contract: JsonObject | null): boolean {
  const root = objectOf(contract?.properties);
  const documents = objectOf(root.documents);
  const item = objectOf(documents.items);
  const fields = objectOf(item.properties);
  const required = item.required;
  const warnings = objectOf(fields.extraction_warnings);
  const warning = objectOf(warnings.items);
  return (
    Object.keys(root).length === 1 &&
    documents.type === "array" &&
    item.type === "object" &&
    Array.isArray(required) &&
    SOURCE_FIELDS.every((key) => required.includes(key)) &&
    objectOf(fields.source_label).type === "string" &&
    objectOf(fields.source_file_id).type === "string" &&
    warnings.type === "array" &&
    warning.type === "string" &&
    Array.isArray(warning.enum) &&
    warning.enum.length === 1 &&
    warning.enum[0] === EXTRACTION_WARNING
  );
}

/** In the core's step_item_map an object defaults to enabled. */
function mapsItems(value: unknown): boolean {
  return value === true || (isJsonObject(value) && value.enabled !== false);
}

export function readsOneFileAtATime(inputConfig: unknown): boolean {
  const input = readRuntimeInput(inputConfig);
  return input.enabled && input.executionMode === "per_source";
}

/**
 * A normal model call cannot vouch for the file identities that the per-source
 * reader inserts. Offer a reversible edit when leaving that mode. Never rewrite
 * the saved contract or change an unrelated single-call step.
 */
export function withoutDocumentSources(draft: StepConfig): JsonObject | null {
  const contract = draft.output_contract;
  if (!contract || draft.output_type !== "json" || !usesCompletionModel(draft)) return null;
  if (readsOneFileAtATime(draft.input_config) || mapsItems(draft.input_config?.item_map))
    return null;

  const root = objectOf(contract.properties);
  const documents = objectOf(root.documents);
  const item = objectOf(documents.items);
  const fields = objectOf(item.properties);
  if (!SOURCE_FIELDS.some((key) => Object.hasOwn(fields, key))) return null;
  for (const key of SOURCE_FIELDS) delete fields[key];
  item.properties = fields;
  if (Array.isArray(item.required)) {
    const required = item.required.filter((key) => !SOURCE_FIELDS.includes(key));
    if (required.length) item.required = required;
    else delete item.required;
  }
  return { ...contract, properties: { ...root, documents: { ...documents, items: item } } };
}

/** The core's step_mapped_execution and publish-time document requirements. */
export function perSourceProblem(step: StepConfig, runtime: RuntimeInput) {
  const readsDocuments =
    step.input_source === "flow_input"
      ? readsOnlyDocuments(step.input_type)
      : (step.input_source === "previous_step" || step.input_source === "all_previous_steps") &&
        (step.input_type === "text" || step.input_type === "any");
  if (!runtime.enabled || !readsDocuments || runtime.inputFormat === "audio") return "input";
  if (
    step.output_type !== "json" ||
    (step.output_mode !== "pass_through" && step.output_mode !== "http_post") ||
    !usesCompletionModel(step)
  ) {
    return "output";
  }
  const config = step.input_config;
  if (
    config?.text_processing != null ||
    config?.long_material != null ||
    mapsItems(config?.item_map)
  ) {
    return "processing";
  }
  if (runtime.maxFiles === null) return "limit";
  if (!hasDocumentContract(step.output_contract)) return "contract";
  return null;
}

// ---------------------------------------------------------------------------
// Reading mode: `input_config.text_processing`.
// ---------------------------------------------------------------------------

export type TextProcessingMode = "process_each_section" | "summarize";

export function readTextProcessingMode(inputConfig: unknown): TextProcessingMode | null {
  const mode = isJsonObject(inputConfig) ? objectOf(inputConfig.text_processing).mode : undefined;
  return mode === "process_each_section" || mode === "summarize" ? mode : null;
}

export function withTextProcessingMode(
  inputConfig: unknown,
  mode: TextProcessingMode | null
): JsonObject | null {
  const config = objectOf(inputConfig);
  if (mode === null) delete config.text_processing;
  else config.text_processing = { ...objectOf(config.text_processing), mode };
  return Object.keys(config).length > 0 ? config : null;
}

/**
 * Whether the step can read its material section by section: only an AI step
 * that passes its answer on in a fixed format and does not already run per
 * file or per item (the core's step_mapped_execution rule).
 */
export function textProcessingEligibility(
  step: Pick<StepConfig, "output_mode" | "output_type" | "input_config">
): "eligible" | "output" | "mapped" {
  if (step.output_mode !== "pass_through" || step.output_type !== "json") return "output";
  const config = objectOf(step.input_config);
  const runtime = objectOf(config.runtime_input);
  if (
    (runtime.enabled === true && runtime.execution_mode === "per_source") ||
    mapsItems(config.item_map)
  ) {
    return "mapped";
  }
  return "eligible";
}

// ---------------------------------------------------------------------------
// Long material: `input_config.long_material = {"mode": "digest"}`. Input
// larger than the step's model reads at once is read in segments; the model
// answers over notes made from them (`long_material.py`).
// ---------------------------------------------------------------------------

export function readLongMaterial(inputConfig: unknown): boolean {
  const value = isJsonObject(inputConfig) ? inputConfig.long_material : undefined;
  return isJsonObject(value) && value.mode === "digest";
}

export function withLongMaterial(inputConfig: unknown, on: boolean): JsonObject | null {
  const config = objectOf(inputConfig);
  if (on) config.long_material = { mode: "digest" };
  else delete config.long_material;
  return Object.keys(config).length > 0 ? config : null;
}

/**
 * Whether the core accepts long material on the step: a completion step
 * (`pass_through` or `http_post` with a model) that does not read its
 * material by section, per item or per file (`step_mapped_execution.py`).
 */
export function longMaterialEligibility(
  step: Pick<StepConfig, "output_mode" | "input_config" | "output_config">
): "eligible" | "output" | "text_processing" | "mapped" {
  if (
    (step.output_mode !== "pass_through" && step.output_mode !== "http_post") ||
    !usesCompletionModel(step)
  ) {
    return "output";
  }
  const config = objectOf(step.input_config);
  if (config.text_processing !== undefined && config.text_processing !== null) {
    return "text_processing";
  }
  const runtime = objectOf(config.runtime_input);
  if (
    (runtime.enabled === true && runtime.execution_mode === "per_source") ||
    mapsItems(config.item_map)
  ) {
    return "mapped";
  }
  return "eligible";
}

// ---------------------------------------------------------------------------
// HTTP: the authored config of `http_get` input and `http_post` output.
// Credentials are write-only: the API returns `{"$secret": "stored"}` for a
// stored secret, and sending the sentinel back keeps it.
// ---------------------------------------------------------------------------

export type SecretSentinel = { $secret: "stored" };
export type SecretValue = string | SecretSentinel;

export function isSecretSentinel(value: unknown): value is SecretSentinel {
  return isJsonObject(value) && value.$secret === "stored";
}

export type HttpAuthMode = "none" | "bearer_token" | "api_key" | "basic_auth";
/** `run_result` sends the finished run's result, built by Eneo, once the run is complete. */
export type HttpBodyMode = components["schemas"]["HttpBodyMode"];

export const HTTP_CONFIG_KEYS = [
  "url",
  "auth",
  "timeout_seconds",
  "body",
  "custom_headers",
  "response_format"
] as const;

export type HttpHeader = { name: string; value: SecretValue; secret: boolean };

/** A row the author left without a name is no header: it is not sent, checked or counted. */
export const headerSent = (header: HttpHeader) => header.name.trim() !== "";

/** True when the URL is https:// with its host written out: the core sends a credential only there. */
export function httpsHostFixed(url: string): boolean {
  return /^https:\/\/[^/?#{]+(?:[/?#]|$)/i.test(url.trim());
}

/**
 * True when a body that sends the run's result may go to the URL: one fixed
 * https address with no variable anywhere, so run data cannot choose where
 * the result goes (the core's rule).
 */
export function runResultUrlFixed(url: string): boolean {
  return httpsHostFixed(url) && !url.includes("{{");
}

/**
 * The message for what is wrong with a call's address, or null. A step that
 * sends the run's result names its own rule for any address it cannot send
 * to: the general one (http:// when the step does not sign in) does not hold
 * for it.
 */
export function httpUrlProblemKey(
  url: string,
  sendsRunResult: boolean
):
  | "flow_step_editor_http_url_missing"
  | "flow_step_editor_http_url_invalid"
  | "flow_step_editor_http_run_result_url_fixed"
  | null {
  const problem = httpUrlProblem(url);
  if (problem === "missing") return "flow_step_editor_http_url_missing";
  if (sendsRunResult && (problem || !runResultUrlFixed(url))) {
    return "flow_step_editor_http_run_result_url_fixed";
  }
  return problem ? "flow_step_editor_http_url_invalid" : null;
}

/**
 * Whether the step sends the run's result: an outbound call whose body Eneo
 * builds once the run is complete (the core's `sends_run_result`). It sends
 * the run's deliverables once the run has completed.
 */
export function sendsRunResult(step: {
  output_mode: OutputMode;
  output_config?: unknown;
}): boolean {
  return (
    step.output_mode === "http_post" &&
    readHttpConfig(step.output_config, "output").body.mode === "run_result"
  );
}

/**
 * The host the step that sends the run's result sends to, or null while its
 * address is not one it can send to (a fixed https address).
 */
export function runResultHost(step: { output_config?: unknown }): string | null {
  const url = readHttpConfig(step.output_config, "output").url.trim();
  if (!runResultUrlFixed(url)) return null;
  try {
    return new URL(url).hostname;
  } catch {
    return null;
  }
}

/**
 * Where the call names a Content-Type header, which a body that sends the
 * run's result sets itself: the API key's header name, or a header that is sent.
 */
export function contentTypeHeaderPart(http: HttpConfig): "auth" | "more" | null {
  const isContentType = (name: string) => name.trim().toLowerCase() === "content-type";
  if (http.auth.mode === "api_key" && isContentType(http.auth.header_name)) return "auth";
  return http.custom_headers.some((header) => headerSent(header) && isContentType(header.name))
    ? "more"
    : null;
}

export type HttpConfig = {
  url: string;
  auth:
    | { mode: "none" }
    | { mode: "bearer_token"; token: SecretValue }
    | { mode: "api_key"; header_name: string; key: SecretValue }
    | { mode: "basic_auth"; username: string; password: SecretValue };
  timeout_seconds: number;
  body: { mode: HttpBodyMode; template?: string | null };
  custom_headers: HttpHeader[];
  response_format: "text" | "json" | null;
};

export function defaultHttpConfig(direction: "input" | "output"): HttpConfig {
  return {
    url: "",
    auth: { mode: "none" },
    timeout_seconds: 30,
    body: { mode: direction === "output" ? "auto" : "none" },
    custom_headers: [],
    response_format: direction === "input" ? "text" : null
  };
}

function secretOf(value: unknown): SecretValue {
  if (typeof value === "string") return value;
  return isSecretSentinel(value) ? { $secret: "stored" } : "";
}

/** The credential the auth mode signs in with (token, key or password); null without one. */
export function httpCredential(auth: HttpConfig["auth"]): SecretValue | null {
  switch (auth.mode) {
    case "bearer_token":
      return auth.token;
    case "api_key":
      return auth.key;
    case "basic_auth":
      return auth.password;
    default:
      return null;
  }
}

export function readHttpConfig(config: unknown, direction: "input" | "output"): HttpConfig {
  const defaults = defaultHttpConfig(direction);
  const record = objectOf(config);
  const auth = objectOf(record.auth);
  const body = objectOf(record.body);
  const bodyMode = body.mode;
  return {
    url: typeof record.url === "string" ? record.url : "",
    auth:
      auth.mode === "bearer_token"
        ? { mode: "bearer_token", token: secretOf(auth.token) }
        : auth.mode === "api_key"
          ? {
              mode: "api_key",
              header_name: typeof auth.header_name === "string" ? auth.header_name : "X-API-Key",
              key: secretOf(auth.key)
            }
          : auth.mode === "basic_auth"
            ? {
                mode: "basic_auth",
                username: typeof auth.username === "string" ? auth.username : "",
                password: secretOf(auth.password)
              }
            : { mode: "none" },
    timeout_seconds:
      typeof record.timeout_seconds === "number" && Number.isFinite(record.timeout_seconds)
        ? record.timeout_seconds
        : defaults.timeout_seconds,
    body: {
      mode:
        bodyMode === "auto" ||
        bodyMode === "json_template" ||
        bodyMode === "text_template" ||
        bodyMode === "none" ||
        bodyMode === "run_result"
          ? bodyMode
          : defaults.body.mode,
      template: typeof body.template === "string" ? body.template : null
    },
    custom_headers: Array.isArray(record.custom_headers)
      ? record.custom_headers.flatMap((item) =>
          isJsonObject(item)
            ? [
                {
                  name: typeof item.name === "string" ? item.name : "",
                  value: secretOf(item.value),
                  secret: item.secret === true
                }
              ]
            : []
        )
      : [],
    response_format:
      record.response_format === "text" || record.response_format === "json"
        ? record.response_format
        : record.response_format === null
          ? null
          : defaults.response_format
  };
}

/** `config` with its HTTP keys replaced; the step's other keys stay. */
export function withHttpConfig(config: unknown, http: HttpConfig): JsonObject {
  const next = objectOf(config);
  next.url = http.url;
  next.auth = { ...http.auth };
  next.timeout_seconds = http.timeout_seconds;
  // Eneo builds the body that sends the run's result; the core refuses a template there.
  next.body =
    http.body.template === undefined ||
    http.body.template === null ||
    http.body.mode === "run_result"
      ? { mode: http.body.mode }
      : { mode: http.body.mode, template: http.body.template };
  next.custom_headers = http.custom_headers.map((header) => ({ ...header }));
  next.response_format = http.response_format;
  return next;
}

/**
 * `config` with each credential of its HTTP call (the auth token, key or
 * password, a secret header's value) as the stored sentinel and the rest as
 * it is: for a request that has no use for a credential, so one typed in the
 * editor stays out of it. Only the save sends what was typed.
 */
export function withStoredSecrets(config: JsonObject | null): JsonObject | null {
  if (!config) return config;
  const next = { ...config };
  if (isJsonObject(config.auth)) {
    const auth = { ...config.auth };
    for (const field of ["token", "key", "password"]) {
      if (field in auth) auth[field] = { $secret: "stored" };
    }
    next.auth = auth;
  }
  if (Array.isArray(config.custom_headers)) {
    next.custom_headers = config.custom_headers.map((header: unknown) =>
      isJsonObject(header) && header.secret === true
        ? { ...header, value: { $secret: "stored" } }
        : header
    );
  }
  return next;
}

/** True when the config already holds an authored HTTP config (an `auth` key). */
export function hasHttpConfig(config: unknown): boolean {
  return isJsonObject(config) && "auth" in config;
}

/** A local check of an authored URL, as the core's normalizer does it. */
export function httpUrlProblem(url: string): "missing" | "invalid" | null {
  const trimmed = url.trim();
  if (!trimmed) return "missing";
  const scheme = /^[A-Za-z][A-Za-z0-9+.-]*:/.exec(trimmed);
  if (scheme && !["http:", "https:"].includes(scheme[0].toLowerCase())) return "invalid";
  const separator = trimmed.indexOf("://");
  if (separator !== -1) {
    let authority = trimmed.slice(separator + 3);
    for (const end of ["/", "?", "#"]) {
      const index = authority.indexOf(end);
      if (index !== -1) authority = authority.slice(0, index);
    }
    if (authority.includes("@")) return "invalid";
  }
  if (trimmed.includes("{{")) return null;
  try {
    return ["http:", "https:"].includes(new URL(trimmed).protocol) ? null : "invalid";
  } catch {
    return "invalid";
  }
}

// ---------------------------------------------------------------------------
// Tool input: `input_config.tool` names one MCP tool and its arguments.
// ---------------------------------------------------------------------------

export type ToolConfig = {
  mcp_server_id: string;
  tool_id: string;
  arguments: JsonObject;
};

export function readToolConfig(inputConfig: unknown): ToolConfig | null {
  const stored = isJsonObject(inputConfig) ? inputConfig.tool : null;
  if (!isJsonObject(stored)) return null;
  const { mcp_server_id, tool_id } = stored;
  if (typeof mcp_server_id !== "string" || !mcp_server_id) return null;
  if (typeof tool_id !== "string" || !tool_id) return null;
  return {
    mcp_server_id,
    tool_id,
    arguments: isJsonObject(stored.arguments) ? stored.arguments : {}
  };
}

/**
 * `input_config` with its tool replaced, or removed for null. An editable
 * step stores exactly these three keys (the core refuses others), so the
 * tool object is written whole; the step's other input settings stay.
 */
export function withToolConfig(inputConfig: unknown, tool: ToolConfig | null): JsonObject | null {
  const next = objectOf(inputConfig);
  delete next.tool;
  if (tool) {
    next.tool = {
      mcp_server_id: tool.mcp_server_id,
      tool_id: tool.tool_id,
      arguments: tool.arguments
    };
  }
  return Object.keys(next).length > 0 ? next : null;
}

/** `arguments` with one argument set, or left out for undefined. */
export function withArgument(stored: JsonObject, name: string, value: unknown): JsonObject {
  const entries = Object.entries(stored).filter(([key]) => key !== name);
  return Object.fromEntries(value === undefined ? entries : [...entries, [name, value]]);
}

export type ToolArgumentSpec = {
  name: string;
  required: boolean;
  type: string | null;
  description: string | null;
  /** What the approved schema says about the value; shown to the author, never enforced here. */
  items: string | null;
  format: string | null;
  minimum: number | null;
  maximum: number | null;
  default: unknown;
};

/** The arguments a tool's approved input schema declares, required first. */
export function toolArguments(inputSchema: unknown): ToolArgumentSpec[] {
  const schema = objectOf(inputSchema);
  const properties = objectOf(schema.properties);
  const required = new Set(
    Array.isArray(schema.required)
      ? schema.required.filter((item): item is string => typeof item === "string")
      : []
  );
  return Object.entries(properties)
    .map(([name, property]) => {
      const spec = objectOf(property);
      return {
        name,
        required: required.has(name),
        type: typeof spec.type === "string" ? spec.type : null,
        description: typeof spec.description === "string" ? spec.description : null,
        items:
          typeof objectOf(spec.items).type === "string"
            ? (objectOf(spec.items).type as string)
            : null,
        format: typeof spec.format === "string" ? spec.format : null,
        minimum: typeof spec.minimum === "number" ? spec.minimum : null,
        maximum: typeof spec.maximum === "number" ? spec.maximum : null,
        default: spec.default
      };
    })
    .sort((left, right) => Number(right.required) - Number(left.required));
}

/** An argument's stored value as the text a field shows: a string as is, else JSON. */
export function argumentText(value: unknown): string {
  if (value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * What a field's text stores for an argument of `type`: a string argument
 * keeps the text, others read it as JSON (a number, a list, true), and empty
 * text leaves the argument out. A reference (`{{…}}`) is always text.
 */
export function argumentValue(
  text: string,
  type: string | null
): { ok: true; value: unknown } | { ok: false } {
  if (!text.trim()) return { ok: true, value: undefined };
  if (type === "string" || text.trim().startsWith("{{")) return { ok: true, value: text };
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return type === null ? { ok: true, value: text } : { ok: false };
  }
}

// ---------------------------------------------------------------------------
// Word template fill: `output_config` holds the template and its bindings.
// ---------------------------------------------------------------------------

export type TemplateFillConfig = {
  templateAssetId: string | null;
  templateName: string | null;
  placeholders: string[];
  bindings: Record<string, string>;
};

export function readTemplateFill(outputConfig: unknown): TemplateFillConfig {
  const config = objectOf(outputConfig);
  return {
    templateAssetId: typeof config.template_asset_id === "string" ? config.template_asset_id : null,
    templateName: typeof config.template_name === "string" ? config.template_name : null,
    placeholders: Array.isArray(config.placeholders)
      ? config.placeholders.filter((item): item is string => typeof item === "string")
      : [],
    bindings: Object.fromEntries(
      Object.entries(objectOf(config.bindings)).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string"
      )
    )
  };
}

/**
 * `output_config` with the chosen template: its id, name and placeholders.
 * Bindings of placeholders it still has stay; a new template drops the
 * checksum of the old one, which publish takes from the asset.
 */
export function withTemplate(
  outputConfig: unknown,
  template: { assetId: string; name: string; placeholders: string[] } | null
): JsonObject | null {
  const next = objectOf(outputConfig);
  const sameTemplate = template !== null && next.template_asset_id === template.assetId;
  if (!sameTemplate) delete next.template_checksum;
  if (template === null) {
    delete next.template_asset_id;
    delete next.template_file_id;
    delete next.template_name;
    next.placeholders = [];
    next.bindings = {};
  } else {
    next.template_asset_id = template.assetId;
    next.template_name = template.name;
    next.placeholders = template.placeholders;
    next.bindings = Object.fromEntries(
      Object.entries(objectOf(next.bindings)).filter(([name]) =>
        template.placeholders.includes(name)
      )
    );
  }
  return next;
}

/** `output_config` with one placeholder's binding set, or removed for null. */
export function withTemplateBinding(
  outputConfig: unknown,
  placeholder: string,
  expression: string | null
): JsonObject {
  const next = objectOf(outputConfig);
  const bindings = objectOf(next.bindings);
  if (expression === null) delete bindings[placeholder];
  else bindings[placeholder] = expression;
  next.bindings = bindings;
  return next;
}

/** A whole output object, which the renderer refuses for one placeholder. */
export function isStructuredTemplateBinding(binding: string): boolean {
  return /^\s*\{\{\s*(?:step_\d+\.output(?:\.structured)?|flow_input|flow\.input|indata_json)\s*\}\}\s*$/.test(
    binding
  );
}

// ---------------------------------------------------------------------------
// Speaker mapping: `output_config.speaker_mapping`.
// ---------------------------------------------------------------------------

export type SpeakerMapping = {
  participantsField: string | null;
  speakerCountField: string | null;
  inferNames: boolean;
};

export function readSpeakerMapping(outputConfig: unknown): SpeakerMapping {
  const block = objectOf(objectOf(outputConfig).speaker_mapping);
  const field = (key: string) => {
    const value = block[key];
    return typeof value === "string" && value.trim() ? value : null;
  };
  return {
    participantsField: field("participants_field"),
    speakerCountField: field("speaker_count_field"),
    inferNames: block.infer_names === true
  };
}

export function withSpeakerMapping(outputConfig: unknown, mapping: SpeakerMapping): JsonObject {
  const next = objectOf(outputConfig);
  next.speaker_mapping = {
    ...objectOf(next.speaker_mapping),
    participants_field: mapping.participantsField,
    speaker_count_field: mapping.speakerCountField,
    infer_names: mapping.inferNames
  };
  return next;
}

// ---------------------------------------------------------------------------
// Citations and the retrieval policy: both only for AI-written output.
// ---------------------------------------------------------------------------

/**
 * Whether the step calls an AI model: its mode answers with one, unless it
 * sends the run's result, which Eneo builds without one. The one owner of
 * the rule; the core keeps the same (`may_call_completion_provider`).
 */
export function usesCompletionModel(step: {
  output_mode: OutputMode;
  output_config?: unknown;
}): boolean {
  const mode = step.output_mode;
  return (
    (mode === "pass_through" || mode === "http_post" || mode === "speaker_mapping") &&
    !sendsRunResult(step)
  );
}

export function supportsCitations(
  step: Pick<StepConfig, "output_type" | "output_mode" | "output_config">
): boolean {
  return step.output_type === "text" && usesCompletionModel(step);
}

export function readCitationsOn(outputConfig: unknown): boolean {
  return objectOf(outputConfig).citation_mode === "inline_inref_sidecar";
}

export function withCitations(outputConfig: unknown, on: boolean): JsonObject | null {
  const next = objectOf(outputConfig);
  if (on) next.citation_mode = "inline_inref_sidecar";
  else delete next.citation_mode;
  return Object.keys(next).length > 0 ? next : null;
}

export type RetrievalPolicyMode = "best_effort" | "fail_closed";

/** The core accepts a retrieval policy only where a model answers with knowledge. */
export function supportsRetrievalPolicy(mode: OutputMode): boolean {
  return mode === "pass_through" || mode === "http_post";
}

export function readRetrievalPolicy(outputConfig: unknown): RetrievalPolicyMode | null {
  const mode = objectOf(objectOf(outputConfig).retrieval_policy).mode;
  return mode === "best_effort" || mode === "fail_closed" ? mode : null;
}

export function withRetrievalPolicy(
  outputConfig: unknown,
  mode: RetrievalPolicyMode | null
): JsonObject | null {
  const next = objectOf(outputConfig);
  if (mode === null) delete next.retrieval_policy;
  else next.retrieval_policy = { version: 1, mode };
  return Object.keys(next).length > 0 ? next : null;
}

// ---------------------------------------------------------------------------
// Deliverable: `output_config.deliverable` marks a step whose text or
// document is one of the run's results, with a label and, for a document, an
// optional file name.
// ---------------------------------------------------------------------------

/** The core's bounds for a deliverable's label and file name, in characters. */
export const DELIVERABLE_LABEL_MAX = 120;
export const DELIVERABLE_FILE_NAME_MAX = 200;

/**
 * `value` made one line as the core makes a deliverable's label (`one_line_start`):
 * NFC, characters that break the line or cannot be seen go, whitespace
 * collapses to single spaces, and the text is cut to `max` characters.
 */
export function oneLineStart(value: string, max = DELIVERABLE_LABEL_MAX): string {
  const visible = Array.from(value.normalize("NFC"))
    .filter((char) => /\s/u.test(char) || !/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(char))
    .join("");
  const line = visible.trim().split(/\s+/u).join(" ");
  return Array.from(line).slice(0, max).join("").trimEnd();
}

/**
 * Whether the step's output can be one of the run's deliverables: text or a
 * document of its own, never a request it sends or a mapping of speakers
 * (the core's `step_can_be_deliverable`).
 */
export function stepCanBeDeliverable(
  step: Pick<StepConfig, "output_type" | "output_mode">
): boolean {
  return (
    ["text", "docx", "pdf"].includes(step.output_type) &&
    step.output_mode !== "http_post" &&
    step.output_mode !== "speaker_mapping"
  );
}

/**
 * Whether the step's output is a file of the run: a deliverable document,
 * the only kind that has a file name (the core's `step_delivers_artifact`).
 */
export function stepDeliversArtifact(
  step: Pick<StepConfig, "output_type" | "output_mode">
): boolean {
  return stepCanBeDeliverable(step) && step.output_type !== "text";
}

/**
 * `output_config` with the deliverable's name and file name made one line,
 * as a save sends them (not cut: a name over the bound is refused and said).
 */
export function withTidyDeliverable(outputConfig: unknown): unknown {
  const deliverable = readDeliverable(outputConfig);
  if (!deliverable) return outputConfig;
  const tidy = (value: string) => oneLineStart(value, Number.POSITIVE_INFINITY);
  const label = tidy(deliverable.label);
  const fileName = deliverable.file_name ? tidy(deliverable.file_name) : undefined;
  if (label === deliverable.label && fileName === (deliverable.file_name || undefined)) {
    return outputConfig;
  }
  return withDeliverable(outputConfig, fileName ? { label, file_name: fileName } : { label });
}

export function readDeliverable(outputConfig: unknown): StepDeliverable | null {
  const stored = objectOf(outputConfig).deliverable;
  if (!isJsonObject(stored)) return null;
  const label = typeof stored.label === "string" ? stored.label : "";
  return typeof stored.file_name === "string" && stored.file_name
    ? { label, file_name: stored.file_name }
    : { label };
}

/** `output_config` with the deliverable set, or removed for null; an empty file name is left out. */
export function withDeliverable(
  outputConfig: unknown,
  deliverable: StepDeliverable | null
): JsonObject | null {
  const next = objectOf(outputConfig);
  if (deliverable === null) delete next.deliverable;
  else {
    next.deliverable = deliverable.file_name
      ? { label: deliverable.label, file_name: deliverable.file_name }
      : { label: deliverable.label };
  }
  return Object.keys(next).length > 0 ? next : null;
}

// ---------------------------------------------------------------------------
// Review after the step.
// ---------------------------------------------------------------------------

export type ReviewChoice = "none" | "view" | "edit";

export function reviewChoiceOf(policy: ReviewPolicy | null): ReviewChoice {
  return policy?.mode === "view" || policy?.mode === "edit" ? policy.mode : "none";
}

/** The policy for a choice; a stored expiry stays when only the mode changes. */
export function withReviewChoice(
  policy: ReviewPolicy | null,
  choice: ReviewChoice
): ReviewPolicy | null {
  if (choice === "none") return null;
  return { ...(policy ?? {}), mode: choice };
}

export function withReviewExpiry(
  policy: ReviewPolicy | null,
  seconds: number | null
): ReviewPolicy | null {
  if (!policy) return null;
  const next: ReviewPolicy = { ...policy };
  if (seconds === null) delete next.expires_after_seconds;
  else next.expires_after_seconds = seconds;
  return next;
}

/** Review cannot follow a step that sends its result away over HTTP. */
export function reviewSupported(mode: OutputMode): boolean {
  return mode !== "http_post";
}

/** A speaker mapping is always reviewed and edited by a person. */
export function reviewLocked(mode: OutputMode): boolean {
  return mode === "speaker_mapping";
}
