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
  ModelCapability,
  LiveModel,
  EmbeddingModel,
  ImageModel,
  RerankModel,
  SecurityClassification,
  SupportedModelKwargs,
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
  family: string;
  dimensionsStr: string;
  maxInputStr: string;
  hosting: string;
  description: string;
  /** Values supplied for this ID. Manual edits are distinguished on a name change. */
  catalogDefaults?: CatalogDefaults;
  /** Prices are scoped to one exact deployment id and one open form. */
  pricesById?: ReadonlyMap<string, DraftPrices>;
  /** USD per million tokens. Converted to USD per token on submit. */
  inputCostPerTokenStr: string;
  outputCostPerTokenStr: string;
  /** USD per minute of audio (transcription only). */
  costPerMinuteStr: string;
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
    vision: false,
    reasoning: false,
    ownReasoningLevels: false,
    reasoningLevels: [],
    knownReasoningLevels: [],
    storedReasoningLevels: NO_STORED_REASONING_LEVELS,
    supportsToolCalling: false,
    family: modelType === "embedding" ? "openai" : providerType || "openai",
    dimensionsStr: "",
    maxInputStr: "",
    hosting: PROVIDER_DEFAULT_HOSTING[providerType] ?? "swe",
    description: "",
    inputCostPerTokenStr: "",
    outputCostPerTokenStr: "",
    costPerMinuteStr: "",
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
    parseInt(draft.maxOutputTokensStr, 10) > 0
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

/** Only compare editable values that would be submitted, never lookup history. */
export function hasDraftChanges(
  draft: ModelDraftState,
  modelType: ModelType,
  providerType: string
): boolean {
  const values = draftToWizardModel(draft);
  const empty = draftToWizardModel(createEmptyDraft(modelType, providerType));
  return (Object.keys(empty) as (keyof WizardModelDraft)[]).some(
    (key) => values[key] !== empty[key]
  );
}

export function draftToWizardModel(draft: ModelDraftState): WizardModelDraft {
  return {
    name: draft.name.trim(),
    displayName: draft.displayName.trim(),
    maxInputTokens: draft.maxInputTokensStr ? parseInt(draft.maxInputTokensStr, 10) : undefined,
    maxOutputTokens: draft.maxOutputTokensStr ? parseInt(draft.maxOutputTokensStr, 10) : undefined,
    vision: draft.vision,
    reasoning: draft.reasoning,
    reasoningEffortOptions:
      draft.reasoning && draft.ownReasoningLevels ? draft.reasoningLevels : undefined,
    supportsToolCalling: draft.supportsToolCalling,
    family: draft.family,
    dimensions: draft.dimensionsStr ? parseInt(draft.dimensionsStr, 10) : undefined,
    maxInput: draft.maxInputStr ? parseInt(draft.maxInputStr, 10) : undefined,
    hosting: draft.hosting,
    description: draft.description.trim() || null,
    inputCostPerToken: tokenCostFromPerMillion(draft.inputCostPerTokenStr),
    outputCostPerToken: tokenCostFromPerMillion(draft.outputCostPerTokenStr),
    costPerMinute: rawCostToNumber(draft.costPerMinuteStr),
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
export type ModelInfo = ModelCapability & Partial<Pick<LiveModel, "mode" | "display_name">>;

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
    vision: false,
    reasoning: false,
    ownReasoningLevels: false,
    reasoningLevels: [],
    knownReasoningLevels: [],
    storedReasoningLevels: NO_STORED_REASONING_LEVELS,
    supportsToolCalling: false,
    family: ("family" in model && model.family) || "openai",
    dimensionsStr: "",
    maxInputStr: "",
    hosting: model.hosting ?? "swe",
    description: model.description ?? "",
    inputCostPerTokenStr: "",
    outputCostPerTokenStr: "",
    costPerMinuteStr: "",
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
    base.inputCostPerTokenStr = perMillionFromTokenCost(model.input_cost_per_token);
    base.outputCostPerTokenStr = perMillionFromTokenCost(model.output_cost_per_token);
  } else if (modelType === "embedding" && "dimensions" in model) {
    base.dimensionsStr = model.dimensions != null ? String(model.dimensions) : "";
    base.maxInputStr = model.max_input != null ? String(model.max_input) : "";
    base.inputCostPerTokenStr = perMillionFromTokenCost(model.input_cost_per_token);
    base.outputCostPerTokenStr = perMillionFromTokenCost(model.output_cost_per_token);
  } else if (modelType === "transcription" && "cost_per_minute" in model) {
    base.costPerMinuteStr = costToString(model.cost_per_minute);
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

type DraftPrices = Pick<
  ModelDraftState,
  "inputCostPerTokenStr" | "outputCostPerTokenStr" | "costPerMinuteStr" | "costPerImageStr"
>;

function hasPrice(prices: DraftPrices): boolean {
  return [
    prices.inputCostPerTokenStr,
    prices.outputCostPerTokenStr,
    prices.costPerMinuteStr,
    prices.costPerImageStr
  ].some((value) => value != null && value !== "");
}

const limitFields = [
  "maxInputTokensStr",
  "maxOutputTokensStr",
  "maxInputStr",
  "dimensionsStr"
] as const;
type LimitField = (typeof limitFields)[number];

/** Record only suggestions actually applied to the form. A lookup can
 * precede a selection for the same ID and supply only some of its values. */
type CatalogDefaults = Partial<
  Pick<ModelDraftState, LimitField | "displayName" | "vision" | "reasoning" | "supportsToolCalling">
> & {
  selected: boolean;
};

/** A typed ID can be a correction. Only drop values still supplied by the
 * previous catalog entry, leaving explicit settings and stored models alone. */
function removeCatalogDefaults(draft: ModelDraftState) {
  const source = draft.catalogDefaults;
  if (!source) return;
  draft.catalogDefaults = undefined;
  if (draft.displayName === source.displayName) draft.displayName = "";
  for (const field of limitFields) {
    // Number inputs can bind a number even when the initial value was text.
    if (String(draft[field]) === source[field]) draft[field] = "";
  }
  if (source.vision) draft.vision = false;
  if (source.supportsToolCalling) draft.supportsToolCalling = false;
  if (source.reasoning && !draft.ownReasoningLevels) draft.reasoning = false;
  draft.knownReasoningLevels = [];
  if (!draft.ownReasoningLevels) draft.reasoningLevels = [];
}

/** Remember even zero and intentionally cleared fields, but never copy
 * one deployment's prices to another as an ID is typed or corrected. */
export function changeDraftName(draft: ModelDraftState, name: string): ModelDraftState {
  const id = name.trim();
  const previous = draft.name.trim();
  if (id === previous) return { ...draft, name };

  const pricesById = new Map(draft.pricesById);
  const { inputCostPerTokenStr, outputCostPerTokenStr, costPerMinuteStr, costPerImageStr } = draft;
  const prices = { inputCostPerTokenStr, outputCostPerTokenStr, costPerMinuteStr, costPerImageStr };
  if (previous && (draft.catalogDefaults || hasPrice(prices) || pricesById.has(previous))) {
    pricesById.set(previous, prices);
  }
  const next = {
    ...draft,
    name,
    pricesById,
    inputCostPerTokenStr: "",
    outputCostPerTokenStr: "",
    costPerMinuteStr: "",
    costPerImageStr: "",
    ...pricesById.get(id)
  };
  removeCatalogDefaults(next);
  return next;
}

function applyModelSettings(
  draft: ModelDraftState,
  info: ModelInfo,
  modelType: ModelType,
  action: "replace" | "fill" | "lookup"
) {
  const previous = draft.catalogDefaults;
  const applied: CatalogDefaults = {
    ...previous,
    selected: action !== "lookup" || !!previous?.selected
  };
  if (action === "replace" || (action === "fill" && !draft.displayName.trim())) {
    draft.displayName = info.display_name ?? info.name;
    applied.displayName = draft.displayName;
  }

  function applyLimit(field: LimitField, value: number | null | undefined) {
    if (action === "fill" && draft[field]) return;
    if (action !== "replace" && value == null) return;
    draft[field] = String(value ?? "");
    applied[field] = draft[field];
  }

  function applyCapability(
    field: "vision" | "supportsToolCalling" | "reasoning",
    value: boolean | undefined
  ) {
    // A prior lookup or manual choice can already have set the switch.
    if (action === "fill" && (previous || draft[field])) return;
    draft[field] = value ?? false;
    applied[field] = draft[field];
    if (field === "reasoning")
      Object.assign(draft, lookedUpReasoningLevels(info.reasoning_effort_options));
  }

  if (modelType === "completion") {
    applyLimit("maxInputTokensStr", info.max_input_tokens);
    applyLimit("maxOutputTokensStr", info.max_output_tokens);
    applyCapability("vision", info.supports_vision);
    applyCapability("supportsToolCalling", info.supports_function_calling);
    applyCapability("reasoning", info.supports_reasoning);
  } else if (modelType === "embedding") {
    applyLimit("dimensionsStr", info.output_vector_size);
    applyLimit("maxInputStr", info.max_input_tokens);
  }
  draft.catalogDefaults = applied;
}

export function applyCatalogModelToDraft(
  draft: ModelDraftState,
  info: ModelInfo,
  modelType: ModelType,
  operation: "select" | "lookup" | "prices-only" = "select"
): ModelDraftState {
  const id = info.name.trim();
  const next = changeDraftName(draft, info.name);
  const source = next.catalogDefaults;
  if (operation === "select") {
    if (source?.selected) return draft;
    applyModelSettings(next, info, modelType, draft.name.trim() === id ? "fill" : "replace");
    if (source || next.pricesById?.has(id) || hasPrice(next)) return next;
  } else if (operation === "lookup") {
    applyModelSettings(next, info, modelType, "lookup");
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
