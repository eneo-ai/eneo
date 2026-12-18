import type { EneoClient } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { createTenantModel, type ModelKind } from "./models";
import {
  NO_STORED_REASONING_LEVELS,
  reasoningLevelsPatch,
  type ReasoningLevel
} from "./reasoning-levels";
import type { EmbeddingFamily, HostingRegion } from "./model-metadata-options";
import type { ProviderCapabilities } from "./model-providers";
import type { Schema } from "@/lib/api/models";

/** Live and static rows share the API contract. Only the form requires flags. */
export type CatalogModel = Schema<"ModelCapability"> &
  Partial<Pick<Schema<"LiveModel">, "display_name" | "mode">> &
  Required<
    Pick<
      Schema<"ModelCapability">,
      "supports_vision" | "supports_function_calling" | "supports_reasoning"
    >
  >;

/** Providers whose API can't enumerate models (Azure lists deployments, not models). */
export const NO_SUGGESTIONS_PROVIDERS = new Set(["azure"]);

function mapCatalogModel(item: Schema<"ModelCapability"> | Schema<"LiveModel">): CatalogModel {
  return {
    ...item,
    supports_vision: item.supports_vision ?? false,
    supports_function_calling: item.supports_function_calling ?? false,
    supports_reasoning: item.supports_reasoning ?? false
  };
}

export interface CatalogResult {
  models: CatalogModel[];
  error: string | null;
}

/**
 * Live model list from a custom provider's API (enriched with LiteLLM
 * capability + cost metadata by the backend). Returns a reason code instead
 * of throwing so the wizard can fall back to the static catalog gracefully.
 */
export async function listProviderModels(
  api: EneoClient,
  providerId: string,
  mode: ModelKind
): Promise<CatalogResult> {
  try {
    const result = await unwrap(
      api.GET("/api/v1/admin/model-providers/{provider_id}/models/", {
        params: { path: { provider_id: providerId }, query: { mode } }
      })
    );
    const models: CatalogModel[] = [];
    for (const row of result) {
      if ("error" in row) return { models: [], error: row.code ?? "provider_model_list_failed" };
      models.push(mapCatalogModel(row));
    }
    return { models, error: null };
  } catch {
    return { models: [], error: "provider_model_list_failed" };
  }
}

/** Static, bundled catalog for a provider type (from the capabilities endpoint). */
export function staticCatalogModels(
  caps: ProviderCapabilities | undefined,
  providerType: string,
  mode: ModelKind
): CatalogModel[] {
  if (NO_SUGGESTIONS_PROVIDERS.has(providerType)) return [];
  const capability = caps?.providers[providerType];
  if (!capability) return [];
  const models = capability.models[mode] ?? [];
  return models.map(mapCatalogModel);
}

/**
 * LiteLLM-backed defaults for a single model id — used to enrich a manually
 * typed model, or a built-in provider's pick that has no live `/models` feed.
 */
export async function getModelDefaults(
  api: EneoClient,
  modelName: string,
  providerType: string,
  mode: ModelKind,
  signal?: AbortSignal
): Promise<CatalogModel | null> {
  try {
    const result = await unwrap(
      api.GET("/api/v1/admin/model-providers/model-defaults/", {
        signal,
        params: { query: { model_name: modelName, provider_type: providerType } }
      })
    );
    if (!result.found || (result.mode && result.mode !== mode)) return null;
    return mapCatalogModel({ name: modelName, ...result });
  } catch {
    return null;
  }
}

/** The display name a pick is created with. */
export function createdName(model: CatalogModel): string {
  return model.display_name?.trim() || model.name;
}

/** The immutable selection and settings reviewed in one validation attempt. */
export type CatalogBatch = Readonly<{
  providerId: string;
  providerType: string;
  mode: ModelKind;
  models: readonly CatalogModel[];
  hosting: HostingRegion;
  embeddingFamily: EmbeddingFamily;
  selectedClassification: { id: string } | null;
  ownLevels: ReadonlyMap<string, ReasoningLevel[]>;
}>;

export async function createCatalogBatch(api: EneoClient, batch: CatalogBatch) {
  const {
    providerId,
    providerType,
    mode,
    models,
    hosting,
    embeddingFamily,
    selectedClassification,
    ownLevels
  } = batch;
  const results = await Promise.allSettled(
    models.map((model) => {
      const fields = {
        provider_id: providerId,
        name: model.name,
        display_name: createdName(model),
        family: providerType,
        hosting,
        security_classification: selectedClassification
      };
      if (mode === "image") {
        return createTenantModel(api, mode, {
          ...fields,
          cost_per_image: model.cost_per_image ?? null,
          default_size: "auto",
          default_quality: "auto"
        });
      }
      if (mode === "rerank") return createTenantModel(api, mode, fields);
      if (mode === "transcription") {
        return createTenantModel(api, mode, {
          ...fields,
          cost_per_minute: model.cost_per_minute ?? null
        });
      }
      const prices = {
        input_cost_per_token: model.input_cost_per_token ?? null,
        output_cost_per_token: model.output_cost_per_token ?? null
      };
      if (mode === "embedding") {
        return createTenantModel(api, mode, {
          ...fields,
          ...prices,
          family: embeddingFamily,
          dimensions: model.output_vector_size ?? null,
          max_input: model.max_input_tokens ?? null
        });
      }
      return createTenantModel(api, mode, {
        ...fields,
        ...prices,
        max_input_tokens: model.max_input_tokens ?? 0,
        max_output_tokens: model.max_output_tokens ?? 0,
        vision: model.supports_vision,
        reasoning: model.supports_reasoning,
        ...reasoningLevelsPatch({
          reasoning: model.supports_reasoning,
          own: ownLevels.has(model.name),
          levels: ownLevels.get(model.name) ?? [],
          stored: NO_STORED_REASONING_LEVELS
        }),
        supports_tool_calling: model.supports_function_calling
      });
    })
  );
  const failures = results.filter((result) => result.status === "rejected");
  // All failed: surface the real error (e.g. "model already exists") and
  // keep the dialog open by throwing so onError runs.
  if (models.length > 0 && failures.length === models.length) {
    throw failures[0]?.reason;
  }
  return {
    total: models.length,
    failed: failures.length,
    ids: results.flatMap((result) => (result.status === "fulfilled" ? [result.value.id] : []))
  };
}
