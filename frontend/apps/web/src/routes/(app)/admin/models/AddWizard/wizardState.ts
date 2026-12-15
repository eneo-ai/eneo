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
  supportsStrictToolSchema?: boolean;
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
  /** Transcription models only: served over the realtime API live transcription uses. */
  supportsRealtime?: boolean;
  /** Image models only: USD per generated image and the request defaults. */
  costPerImage?: number | null;
  defaultSize?: ImageSize;
  defaultQuality?: ImageQuality;
  /** Rerank models only. */
  candidateFactor?: number;
  maxCandidates?: number;
  securityClassification?: SecurityClassification | null;
}

export interface WizardData {
  selectedProviderId: string | null;
  isCreatingNewProvider: boolean;
  selectedProviderType: string;
  models: WizardModelDraft[];
}

export function createEmptyWizardData(): WizardData {
  return {
    selectedProviderId: null,
    isCreatingNewProvider: false,
    selectedProviderType: "openai",
    models: []
  };
}
