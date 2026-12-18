/*
 * Copyright (c) 2026 Sundsvalls Kommun
 *
 * Wizard data shape and a small factory for building the empty initial state.
 * Lives outside the Svelte component so step children can type their props
 * against the same source of truth without triggering a Svelte recompile.
 */
import type { ReasoningEffortLevel } from "$lib/features/ai-models/ModelKwargCapabilities";
import type { SecurityClassification } from "@eneo/eneo-js";
import type { ImageQuality, ImageSize } from "$lib/features/ai-models/imageModelOptions";

import { createEmptyDraft, type ModelDraftState, type ModelType } from "./models/draft";

export type WizardStepId = "provider" | "credentials" | "models";

export interface WizardModelDraft {
  name: string;
  displayName: string;
  maxInputTokens?: number;
  maxOutputTokens?: number;
  vision?: boolean;
  reasoning?: boolean;
  /** Levels set by hand; left out, Eneo discovers the model's levels. */
  reasoningEffortOptions?: ReasoningEffortLevel[];
  supportsToolCalling?: boolean;
  family?: string;
  dimensions?: number;
  maxInput?: number;
  hosting?: string;
  description?: string | null;
  /** USD per token. Used by completion + embedding models. */
  inputCostPerToken?: number | null;
  outputCostPerToken?: number | null;
  /** USD per minute of audio. Used by transcription models. */
  costPerMinute?: number | null;
  /** Image models only: USD per generated image and the request defaults. */
  costPerImage?: number | null;
  defaultSize?: ImageSize;
  defaultQuality?: ImageQuality;
  /** Rerank models only. */
  candidateFactor?: number;
  maxCandidates?: number;
  securityClassification?: SecurityClassification | null;
}

export interface ProviderSelection {
  providerId: string | null;
  isNew: boolean;
  providerType: string;
}

export interface WizardData extends ProviderSelection {
  models: WizardModelDraft[];
  draft: ModelDraftState;
}

export function createWizardData(
  modelType: ModelType,
  provider: ProviderSelection = { providerId: null, isNew: false, providerType: "openai" }
): WizardData {
  return {
    ...provider,
    models: [],
    draft: createEmptyDraft(modelType, provider.providerType)
  };
}
