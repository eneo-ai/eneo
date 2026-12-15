/*
 * Copyright (c) 2026 Sundsvalls Kommun
 *
 * In-progress model state used by both the AddWizard (Step 3) and the
 * EditModelDialog. Number-typed fields are kept as strings while the user
 * is typing to avoid the usual "0/NaN/empty" race; they are converted on
 * submit.
 */
import type {
  CompletionModel,
  EmbeddingModel,
  ImageModel,
  RerankModel,
  SecurityClassification,
  SupportedModelKwargs,
  TenantCompletionModelCreate,
  TenantCompletionModelUpdate,
  TenantTranscriptionModelCreate,
  TenantTranscriptionModelUpdate,
  TranscriptionModel
} from "@eneo/eneo-js";
import {
  REASONING_EFFORT_LEVELS,
  type ReasoningEffortLevel
} from "$lib/features/ai-models/ModelKwargCapabilities";
import type { WizardModelDraft } from "../wizardState";
import { PROVIDER_DEFAULT_HOSTING } from "../../modelProviderCapabilities";
import {
  isImageQuality,
  isImageSize,
  type ImageQuality,
  type ImageSize
} from "$lib/features/ai-models/imageModelOptions";

export type ModelType = "completion" | "embedding" | "transcription" | "image" | "rerank";
export type AnyCatalogModel =
  CompletionModel | EmbeddingModel | TranscriptionModel | ImageModel | RerankModel;

export interface ModelDraftState {
  name: string;
  displayName: string;
  maxInputTokensStr: string;
  maxOutputTokensStr: string;
  maxInputTokensTouched: boolean;
  maxOutputTokensTouched: boolean;
  vision: boolean;
  reasoning: boolean;
  /** The administrator sets the model's reasoning levels; off leaves them to Eneo. */
  ownReasoningLevels: boolean;
  /**
   * The levels ticked, from least to most effort. Sent only with
   * `ownReasoningLevels`. They start as the levels the model has, so that
   * taking them over changes nothing until a box is touched, and empty for a
   * model Eneo knows no levels of.
   */
  reasoningLevels: ReasoningEffortLevel[];
  /**
   * What Eneo finds for the model by itself: the discovered levels saved on
   * it, or those a lookup gave for a model being added. Empty when it knows none.
   */
  knownReasoningLevels: ReasoningEffortLevel[];
  /** What the model had when the draft was made: nothing for a new model. */
  storedReasoningLevels: StoredReasoningLevels;
  supportsToolCalling: boolean;
  /** The model identifier the strict tool-schema declaration was made for,
   *  or null when undeclared. A declaration belongs to one provider route:
   *  the moment the identifier differs, the declaration is ineffective until
   *  the admin declares it again for the new route (the server withdraws it
   *  the same way when a route moves). Effective only with tool calling. */
  strictToolSchemaRoute: string | null;
  /** Whether the admin changed the declaration during this edit. An update
   *  carries the flag only then; an untouched declaration is not fresh intent
   *  and must not resurrect what the server withdrew meanwhile. */
  strictToolSchemaTouched: boolean;
  family: string;
  dimensionsStr: string;
  maxInputStr: string;
  hosting: string;
  description: string;
  /** USD per token. Stored as a string while the user types so empty input is
   *  unambiguous (vs. NaN/0). Converted on submit. */
  inputCostPerTokenStr: string;
  outputCostPerTokenStr: string;
  /** USD per minute of audio (transcription only). */
  costPerMinuteStr: string;
  /** Transcription only: the model is served over the realtime API that
   *  live transcription uses. The server accepts it only for vLLM providers. */
  supportsRealtime: boolean;
  /** USD per generated image (image only). */
  costPerImageStr: string;
  /** Request defaults the image tool uses when the assistant does not ask. */
  defaultSize: ImageSize;
  defaultQuality: ImageQuality;
  /** Rerank models only: candidates scored per requested chunk, and at most per search. */
  candidateFactorStr: string;
  maxCandidatesStr: string;
  securityClassification: SecurityClassification | null;
}

/** Defaults and allowed ranges; the backend and the database enforce the same. */
export const RERANK_CANDIDATE_FACTOR = { default: 5, min: 1, max: 20 } as const;
export const RERANK_MAX_CANDIDATES = { default: 100, min: 1, max: 1000 } as const;

// `bind:value` on a number input stores a number despite the string type.
function wholeNumberIn(value: string | number, range: { min: number; max: number }): boolean {
  const n = Number(value);
  return String(value).trim() !== "" && Number.isInteger(n) && n >= range.min && n <= range.max;
}

export function hasValidRerankCandidateSettings(draft: ModelDraftState): boolean {
  return (
    wholeNumberIn(draft.candidateFactorStr, RERANK_CANDIDATE_FACTOR) &&
    wholeNumberIn(draft.maxCandidatesStr, RERANK_MAX_CANDIDATES)
  );
}

export interface StoredReasoningLevels {
  levels: ReasoningEffortLevel[];
  /** Set by an administrator, not discovered. */
  isOwn: boolean;
}

const NO_STORED_REASONING_LEVELS: StoredReasoningLevels = { levels: [], isOwn: false };

/** The levels a model offers today, and whether an administrator set them by hand. */
export function storedReasoningLevels(model: {
  supported_model_kwargs?: SupportedModelKwargs | null;
}): StoredReasoningLevels {
  const capability = model.supported_model_kwargs?.reasoning_effort;
  const options =
    capability?.supported && capability.control === "select" ? (capability.options ?? []) : [];
  return { levels: namedReasoningLevels(options), isOwn: capability?.manual === true };
}

function namedReasoningLevels(options: readonly string[]): ReasoningEffortLevel[] {
  return REASONING_EFFORT_LEVELS.filter((level) => options.includes(level));
}

/**
 * Takes what a lookup says of a model's levels: they fill the boxes, and are
 * no longer the administrator's own. A model the lookup knows no levels of
 * leaves the boxes empty.
 */
export function lookedUpReasoningLevels(
  options: readonly string[] | undefined
): Pick<ModelDraftState, "ownReasoningLevels" | "reasoningLevels" | "knownReasoningLevels"> {
  const levels = namedReasoningLevels(options ?? []);
  return { ownReasoningLevels: false, reasoningLevels: levels, knownReasoningLevels: levels };
}

/**
 * What a save says about a model's levels. Nothing for a model that does not
 * reason (the backend drops levels set by hand with the flag) and nothing when
 * they are as the draft found them: a save of something else must not write
 * back levels that were changed elsewhere meanwhile. `null` gives levels set
 * by hand back to Eneo.
 */
export function reasoningLevelsPatch(
  draft: Pick<
    ModelDraftState,
    "reasoning" | "ownReasoningLevels" | "reasoningLevels" | "storedReasoningLevels"
  >
): { reasoning_effort_options?: ReasoningEffortLevel[] | null } {
  const stored = draft.storedReasoningLevels;
  if (!draft.reasoning) return {};
  if (!draft.ownReasoningLevels) return stored.isOwn ? { reasoning_effort_options: null } : {};
  // Both lists are in effort order.
  const untouched = stored.isOwn && draft.reasoningLevels.join() === stored.levels.join();
  return untouched ? {} : { reasoning_effort_options: draft.reasoningLevels };
}

export function createEmptyDraft(modelType: ModelType, providerType: string): ModelDraftState {
  return {
    name: "",
    displayName: "",
    maxInputTokensStr: "",
    maxOutputTokensStr: "",
    maxInputTokensTouched: false,
    maxOutputTokensTouched: false,
    vision: false,
    reasoning: false,
    ownReasoningLevels: false,
    reasoningLevels: [],
    knownReasoningLevels: [],
    storedReasoningLevels: NO_STORED_REASONING_LEVELS,
    supportsToolCalling: false,
    strictToolSchemaRoute: null,
    strictToolSchemaTouched: false,
    family: modelType === "embedding" ? "openai" : providerType || "openai",
    dimensionsStr: "",
    maxInputStr: "",
    hosting: PROVIDER_DEFAULT_HOSTING[providerType] ?? "swe",
    description: "",
    inputCostPerTokenStr: "",
    outputCostPerTokenStr: "",
    costPerMinuteStr: "",
    supportsRealtime: false,
    costPerImageStr: "",
    defaultSize: "auto",
    defaultQuality: "auto",
    candidateFactorStr: String(RERANK_CANDIDATE_FACTOR.default),
    maxCandidatesStr: String(RERANK_MAX_CANDIDATES.default),
    securityClassification: null
  };
}

const TOKENS_PER_MILLION = 1_000_000;

/**
 * Per-token cost columns are `Numeric(20, 12)` (Postgres) — at most 8 integer
 * digits, i.e. strictly less than 10^8 USD per token. Translated into the
 * per-1M-tokens admins type, that's < 10^14. Per-minute cost is `Numeric(20, 6)`
 * which independently allows < 10^14 USD per minute. We use a single shared
 * cap for all three fields so the form can validate before the DB rejects.
 *
 * Mirror change: `backend/src/eneo/database/tables/ai_models_table.py` —
 * keep the `Numeric(...)` precisions and this constant in sync.
 */
export const MAX_COST_INPUT = 99_999_999_999_999;
const MAX_TOKEN_COST_PER_TOKEN = MAX_COST_INPUT / TOKENS_PER_MILLION;

/** Coerce a `<Input type="number" bind:value>` field to a finite number,
 *  returning null for empty/blank/non-numeric input. */
export function rawCostToNumber(value: string | number | null | undefined): number | null {
  if (value == null) return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : null;
}

/** Returns the first cost field whose entered value exceeds the DB cap, or
 *  null when all are safe. Compares against the per-1M / per-minute value
 *  the admin typed — same units as `MAX_COST_INPUT`, no conversion. */
export function findDraftCostOverflow(
  draft: ModelDraftState
): "input" | "output" | "perMinute" | "perImage" | null {
  const candidates: Array<["input" | "output" | "perMinute" | "perImage", string | number]> = [
    ["input", draft.inputCostPerTokenStr],
    ["output", draft.outputCostPerTokenStr],
    ["perMinute", draft.costPerMinuteStr],
    ["perImage", draft.costPerImageStr]
  ];
  for (const [key, raw] of candidates) {
    const n = rawCostToNumber(raw);
    if (n != null && Math.abs(n) > MAX_COST_INPUT) return key;
  }
  return null;
}

/** Same overflow check as `findDraftCostOverflow`, but for already-converted
 *  WizardModelDraft values (token cost stored per-token). The per-token DB
 *  cap is `MAX_COST_INPUT / TOKENS_PER_MILLION`; absolute values (per
 *  minute, per image) share the same `MAX_COST_INPUT` budget directly. */
export function isCostValueOverflow(value: number | null | undefined, absolute = false): boolean {
  if (value == null || !Number.isFinite(value)) return false;
  const cap = absolute ? MAX_COST_INPUT : MAX_TOKEN_COST_PER_TOKEN;
  return Math.abs(value) > cap;
}

/**
 * Completion models cannot be saved without positive token budgets — the
 * backend rejects 0/null and downstream tokenizer math divides by them.
 * Embedding and transcription drafts have no equivalent constraint.
 */
export function hasValidCompletionTokenBudgets(draft: ModelDraftState): boolean {
  return (
    draft.maxInputTokensStr !== "" &&
    parseInt(draft.maxInputTokensStr, 10) > 0 &&
    draft.maxOutputTokensStr !== "" &&
    parseInt(draft.maxOutputTokensStr, 10) > 0 &&
    hasValidDeclaredCapacity(draft)
  );
}

/** Every capacity field a draft states must be a positive whole number.
 *  Saving a completion model also needs both fields filled in
 *  (hasValidCompletionTokenBudgets). */
export function hasValidDeclaredCapacity(draft: ModelDraftState): boolean {
  const declared = [draft.maxInputTokensStr, draft.maxOutputTokensStr];
  return declared.every(
    (value) => !value || (Number.isInteger(Number(value)) && Number(value) > 0)
  );
}

/**
 * "Complete enough to be saved." Mirrors the rules used by the original
 * StepModels.canAddModel — embeddings and transcription only need a name
 * and display name; completion also requires non-zero token budgets.
 */
export function isDraftComplete(draft: ModelDraftState, modelType: ModelType): boolean {
  if (draft.name.trim() === "" || draft.displayName.trim() === "") return false;
  if (modelType === "rerank") return hasValidRerankCandidateSettings(draft);
  if (modelType !== "completion") return true;
  return hasValidCompletionTokenBudgets(draft);
}

/**
 * Form ↔ API unit boundary for token-priced models.
 *
 * The DB column stores USD per *single* token (matches LiteLLM and what the
 * usage-stats math expects). Admins, however, expect to type "5" for "$5 per
 * 1M tokens" because that is how every provider quotes prices today. These
 * helpers convert between the two representations and live here so all
 * callers (wizard, edit dialog, catalog lookup) stay in agreement.
 */
export function tokenCostFromPerMillion(value: string | number | null | undefined): number | null {
  const n = rawCostToNumber(value);
  return n == null ? null : n / TOKENS_PER_MILLION;
}

export function perMillionFromTokenCost(value: number | string | null | undefined): string {
  if (value == null) return "";
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return "";
  // toPrecision(10) trims float-mul noise like 5e-6 * 1e6 = 4.999999999999999.
  return Number((n * TOKENS_PER_MILLION).toPrecision(10)).toString();
}

/** The model identifier as a request submits it. The route a declaration
 *  is bound to, the identifier compared against it, and the name on the wire
 *  are one value, so what the form shows is what the server stores. */
export function submittedModelName(draft: ModelDraftState): string {
  return draft.name.trim();
}

/** Changing the identifier keeps both token limits: a completion model needs
 *  them to serve any request, so only an explicit new value replaces them. */
export function setDraftModelName(draft: ModelDraftState, name: string): void {
  draft.name = name;
}

/** Whether the strict tool-schema declaration applies to the draft's current
 *  route. Changing the identifier (typing, or picking a catalog model) makes
 *  a declaration ineffective; declaring again binds it to the new route. */
export function isStrictToolSchemaDeclared(draft: ModelDraftState): boolean {
  return (
    draft.strictToolSchemaRoute !== null &&
    draft.strictToolSchemaRoute === submittedModelName(draft)
  );
}

export function declareStrictToolSchema(draft: ModelDraftState, declared: boolean): void {
  draft.strictToolSchemaRoute = declared ? submittedModelName(draft) : null;
  draft.strictToolSchemaTouched = true;
}

type CompletionCapabilityField =
  "vision" | "reasoning" | "supports_tool_calling" | "supports_strict_tool_schema";

/** The capability fields of a create request: a total projection, there is
 *  no server state to preserve. */
export function completionCreateCapabilities(
  model: WizardModelDraft
): Required<Pick<TenantCompletionModelCreate, CompletionCapabilityField>> {
  return {
    vision: model.vision ?? false,
    reasoning: model.reasoning ?? false,
    supports_tool_calling: model.supportsToolCalling ?? false,
    supports_strict_tool_schema: model.supportsStrictToolSchema ?? false
  };
}

/** The capability fields of an update request: a patch. The strict
 *  declaration travels only when the admin changed it in this edit; left
 *  untouched it is omitted, so the server's own withdrawal on a route move
 *  stands and a stale form cannot declare a route nobody assessed. */
export function completionUpdateCapabilities(
  draft: ModelDraftState
): Pick<TenantCompletionModelUpdate, CompletionCapabilityField> {
  return {
    vision: draft.vision,
    reasoning: draft.reasoning,
    supports_tool_calling: draft.supportsToolCalling,
    ...(draft.strictToolSchemaTouched
      ? { supports_strict_tool_schema: isStrictToolSchemaDeclared(draft) }
      : {})
  };
}

type TranscriptionCapabilityField = "supports_realtime";

/** The capability fields of a transcription create request, total like the
 *  completion projection. */
export function transcriptionCreateCapabilities(
  model: WizardModelDraft
): Required<Pick<TenantTranscriptionModelCreate, TranscriptionCapabilityField>> {
  return { supports_realtime: model.supportsRealtime ?? false };
}

/** The capability fields of a transcription update request. The flag always
 *  travels, so turning it off reaches the server as well as turning it on. */
export function transcriptionUpdateCapabilities(
  draft: ModelDraftState
): Pick<TenantTranscriptionModelUpdate, TranscriptionCapabilityField> {
  return { supports_realtime: draft.supportsRealtime };
}

/** Apply a catalogue answer's ceilings to a draft.
 *
 *  A dimension the catalogue does not state is not a declaration: that field
 *  keeps whatever the admin left there and stays untouched, so a later save
 *  leaves the stored limit as it is.
 */
export function applyCatalogueCeilings(
  draft: ModelDraftState,
  answer: { max_input_tokens?: number | null; max_output_tokens?: number | null }
): void {
  if (answer.max_input_tokens != null) {
    draft.maxInputTokensStr = String(answer.max_input_tokens);
    draft.maxInputTokensTouched = true;
  }
  if (answer.max_output_tokens != null) {
    draft.maxOutputTokensStr = String(answer.max_output_tokens);
    draft.maxOutputTokensTouched = true;
  }
}

/** The ceilings a save states. An untouched or blank field is omitted, so the
 *  server keeps its stored value; the API refuses null, and the save guard
 *  (hasValidCompletionTokenBudgets) refuses a blank field before this runs. */
export function completionUpdateCeilings(
  draft: ModelDraftState
): Pick<TenantCompletionModelUpdate, "max_input_tokens" | "max_output_tokens"> {
  return {
    ...(draft.maxInputTokensTouched && draft.maxInputTokensStr
      ? { max_input_tokens: Number(draft.maxInputTokensStr) }
      : {}),
    ...(draft.maxOutputTokensTouched && draft.maxOutputTokensStr
      ? { max_output_tokens: Number(draft.maxOutputTokensStr) }
      : {})
  } satisfies Pick<TenantCompletionModelUpdate, "max_input_tokens" | "max_output_tokens">;
}

export function draftToWizardModel(draft: ModelDraftState): WizardModelDraft {
  return {
    name: submittedModelName(draft),
    displayName: draft.displayName,
    maxInputTokens: draft.maxInputTokensStr ? parseInt(draft.maxInputTokensStr, 10) : undefined,
    maxOutputTokens: draft.maxOutputTokensStr ? parseInt(draft.maxOutputTokensStr, 10) : undefined,
    vision: draft.vision,
    reasoning: draft.reasoning,
    reasoningEffortOptions:
      draft.reasoning && draft.ownReasoningLevels ? draft.reasoningLevels : undefined,
    supportsToolCalling: draft.supportsToolCalling,
    supportsStrictToolSchema: isStrictToolSchemaDeclared(draft),
    family: draft.family,
    dimensions: draft.dimensionsStr ? parseInt(draft.dimensionsStr, 10) : undefined,
    maxInput: draft.maxInputStr ? parseInt(draft.maxInputStr, 10) : undefined,
    hosting: draft.hosting,
    description: draft.description.trim() || null,
    inputCostPerToken: tokenCostFromPerMillion(draft.inputCostPerTokenStr),
    outputCostPerToken: tokenCostFromPerMillion(draft.outputCostPerTokenStr),
    costPerMinute: rawCostToNumber(draft.costPerMinuteStr),
    supportsRealtime: draft.supportsRealtime,
    costPerImage: rawCostToNumber(draft.costPerImageStr),
    defaultSize: draft.defaultSize,
    defaultQuality: draft.defaultQuality,
    candidateFactor: Number(draft.candidateFactorStr),
    maxCandidates: Number(draft.maxCandidatesStr),
    securityClassification: draft.securityClassification
  };
}

/**
 * Catalog model info shape returned by both the live `/v1/models` endpoint
 * and the static LiteLLM fallback. Kept in this module so all consumers
 * agree on the field names.
 */
export interface ModelInfo {
  name: string;
  display_name?: string;
  mode?: string;
  max_input_tokens?: number;
  max_output_tokens?: number;
  supports_vision?: boolean;
  supports_function_calling?: boolean;
  supports_reasoning?: boolean;
  /** The levels the registry lists for the model; empty or absent when it lists none. */
  reasoning_effort_options?: string[];
  output_vector_size?: number;
  input_cost_per_token?: number | null;
  output_cost_per_token?: number | null;
  cost_per_minute?: number | null;
  cost_per_image?: number | null;
}

/** Stringify a USD cost coming from the backend (which may be string or number). */
function costToString(value: number | string | null | undefined): string {
  if (value == null) return "";
  return typeof value === "number" ? String(value) : value;
}

/**
 * Build a draft from an existing model record. Used by EditModelDialog so
 * the same form component can power both create and edit flows.
 */
export function modelToDraft(model: AnyCatalogModel, modelType: ModelType): ModelDraftState {
  const base: ModelDraftState = {
    name: model.name,
    displayName: ("nickname" in model && model.nickname) || model.name,
    maxInputTokensStr: "",
    maxOutputTokensStr: "",
    maxInputTokensTouched: false,
    maxOutputTokensTouched: false,
    vision: false,
    reasoning: false,
    ownReasoningLevels: false,
    reasoningLevels: [],
    knownReasoningLevels: [],
    storedReasoningLevels: NO_STORED_REASONING_LEVELS,
    supportsToolCalling: false,
    strictToolSchemaRoute: null,
    strictToolSchemaTouched: false,
    family: ("family" in model && model.family) || "openai",
    dimensionsStr: "",
    maxInputStr: "",
    hosting: model.hosting ?? "swe",
    description: model.description ?? "",
    inputCostPerTokenStr: "",
    outputCostPerTokenStr: "",
    costPerMinuteStr: "",
    supportsRealtime: false,
    costPerImageStr: "",
    defaultSize: "auto",
    defaultQuality: "auto",
    candidateFactorStr: String(RERANK_CANDIDATE_FACTOR.default),
    maxCandidatesStr: String(RERANK_MAX_CANDIDATES.default),
    securityClassification: model.security_classification ?? null
  };

  if (modelType === "completion" && "max_input_tokens" in model) {
    base.maxInputTokensStr = String(model.max_input_tokens ?? "");
    base.maxOutputTokensStr = String(model.max_output_tokens ?? "");
    base.vision = model.vision ?? false;
    base.reasoning = model.reasoning ?? false;
    const stored = storedReasoningLevels(model);
    base.storedReasoningLevels = stored;
    base.ownReasoningLevels = stored.isOwn;
    base.reasoningLevels = stored.levels;
    base.knownReasoningLevels = stored.isOwn ? [] : stored.levels;
    base.supportsToolCalling = model.supports_tool_calling ?? false;
    base.strictToolSchemaRoute =
      "supports_strict_tool_schema" in model && model.supports_strict_tool_schema
        ? model.name
        : null;
    base.inputCostPerTokenStr = perMillionFromTokenCost(model.input_cost_per_token);
    base.outputCostPerTokenStr = perMillionFromTokenCost(model.output_cost_per_token);
  } else if (modelType === "embedding" && "dimensions" in model) {
    base.dimensionsStr = model.dimensions != null ? String(model.dimensions) : "";
    base.maxInputStr = model.max_input != null ? String(model.max_input) : "";
    base.inputCostPerTokenStr = perMillionFromTokenCost(model.input_cost_per_token);
    base.outputCostPerTokenStr = perMillionFromTokenCost(model.output_cost_per_token);
  } else if (modelType === "transcription" && "cost_per_minute" in model) {
    base.costPerMinuteStr = costToString(model.cost_per_minute);
    base.supportsRealtime = model.supports_realtime ?? false;
  } else if (modelType === "image" && "cost_per_image" in model) {
    base.costPerImageStr = costToString(model.cost_per_image);
    base.defaultSize = isImageSize(model.default_size) ? model.default_size : "auto";
    base.defaultQuality = isImageQuality(model.default_quality) ? model.default_quality : "auto";
  } else if (modelType === "rerank" && "max_candidates" in model) {
    base.candidateFactorStr = String(model.candidate_factor);
    base.maxCandidatesStr = String(model.max_candidates);
  }

  return base;
}

export function applyCatalogModelToDraft(
  draft: ModelDraftState,
  info: ModelInfo,
  modelType: ModelType
): ModelDraftState {
  const next: ModelDraftState = {
    ...draft,
    displayName: info.display_name ?? info.name
  };
  setDraftModelName(next, info.name);
  if (modelType === "completion") {
    next.maxInputTokensStr = info.max_input_tokens != null ? String(info.max_input_tokens) : "";
    next.maxInputTokensTouched = true;
    next.maxOutputTokensStr = info.max_output_tokens != null ? String(info.max_output_tokens) : "";
    next.maxOutputTokensTouched = true;
    next.vision = info.supports_vision ?? false;
    next.reasoning = info.supports_reasoning ?? false;
    Object.assign(next, lookedUpReasoningLevels(info.reasoning_effort_options));
    next.supportsToolCalling = info.supports_function_calling ?? false;
  } else if (modelType === "embedding") {
    next.dimensionsStr = info.output_vector_size != null ? String(info.output_vector_size) : "";
    next.maxInputStr = info.max_input_tokens != null ? String(info.max_input_tokens) : "";
  }
  if (modelType === "transcription") {
    if (info.cost_per_minute != null) next.costPerMinuteStr = String(info.cost_per_minute);
  } else if (modelType === "image") {
    if (info.cost_per_image != null) next.costPerImageStr = String(info.cost_per_image);
  } else if (modelType !== "rerank") {
    if (info.input_cost_per_token != null) {
      next.inputCostPerTokenStr = perMillionFromTokenCost(info.input_cost_per_token);
    }
    if (info.output_cost_per_token != null) {
      next.outputCostPerTokenStr = perMillionFromTokenCost(info.output_cost_per_token);
    }
  }
  return next;
}
