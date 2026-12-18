/*
 * Copyright (c) 2026 Sundsvalls Kommun
 *
 * Resolve the list of model suggestions for a given provider/mode.
 *
 * Strategy:
 *   1. Always try the provider's live `/v1/models` first — the backend
 *      enriches each entry with capability metadata from litellm.model_cost.
 *   2. If the response is empty or fails, fall back to the static LiteLLM
 *      catalog shipped via the capabilities endpoint.
 *   3. Some providers (Azure) cannot list models at all; we skip both.
 */
import { m } from "$lib/paraglide/messages";
import type { Eneo } from "@eneo/eneo-js";
import { getErrorMessage, getProviderFailureMessage } from "$lib/core/errors";
import {
  NO_SUGGESTIONS_PROVIDERS,
  type ModelProviderCapabilities
} from "../../modelProviderCapabilities";
import type { ModelInfo, ModelType } from "./draft";

export interface LoadResult {
  models: ModelInfo[];
  error: string | null;
}

export async function loadLiveModels(
  eneo: Eneo,
  providerId: string,
  modelType: ModelType
): Promise<LoadResult> {
  try {
    const result = await eneo.modelProviders.listModels({ id: providerId, mode: modelType });
    const models: ModelInfo[] = [];
    for (const row of result) {
      if ("error" in row)
        return {
          models: [],
          error: getProviderFailureMessage(row.code) ?? m.provider_model_list_failed()
        };
      models.push(row);
    }
    return { models, error: null };
  } catch (error: unknown) {
    return { models: [], error: getErrorMessage(error) };
  }
}

export function staticCatalog(
  capabilities: ModelProviderCapabilities | null,
  providerType: string,
  modelType: ModelType
): ModelInfo[] {
  if (NO_SUGGESTIONS_PROVIDERS.has(providerType)) return [];
  if (!capabilities) return [];
  const cap = capabilities.providers[providerType];
  if (!cap) return [];
  return cap.models[modelType] ?? [];
}

export function providerSupportsMode(
  capabilities: ModelProviderCapabilities | null,
  providerType: string,
  modelType: ModelType
): "supported" | "unsupported" | "unknown" {
  if (!capabilities) return "unknown";
  if (Object.keys(capabilities.providers).length === 0) return "unknown";
  const cap = capabilities.providers[providerType];
  if (!cap) return "unknown";
  return cap.modes?.includes(modelType) ? "supported" : "unsupported";
}

export function isSelfHostedProvider(
  capabilities: ModelProviderCapabilities | null,
  providerType: string
): boolean {
  if (!capabilities) return false;
  const cap = capabilities.providers[providerType];
  if (!cap) return false;
  return Object.keys(cap.models ?? {}).length === 0;
}

// Re-exported so `ModelSuggestions` and other in-folder consumers don't have
// to reach across to `$lib/features/ai-models`. The canonical implementation
// lives in `formatModelStats.ts`.
export { formatTokens } from "$lib/features/ai-models/formatModelStats";
