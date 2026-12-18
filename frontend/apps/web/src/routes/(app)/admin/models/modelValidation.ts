import { EneoError, type Eneo } from "@eneo/eneo-js";
import { getErrorMessage, getProviderFailureMessage } from "$lib/core/errors";
import { m } from "$lib/paraglide/messages";
import type { ModelType } from "./AddWizard/models/draft";

type SavedModelType = `${ModelType}Model`;

/** All drafts can change ID. Of saved models only completions can. */
export function modelRegionAdvice(savedType?: SavedModelType) {
  return !savedType || savedType === "completionModel"
    ? m.model_region_edit()
    : m.model_region_replace();
}

export function modelAdminError(error: unknown, fallback: string, savedType?: SavedModelType) {
  return error instanceof EneoError && error.response?.code === "unsupported_bedrock_region"
    ? modelRegionAdvice(savedType)
    : getErrorMessage(error, fallback);
}

type ProbeOutcome = { status: "success" } | { status: "warning" | "blocked"; message: string };

/** A completed probe may warn. A refused or interrupted request always blocks. */
export async function probeModel(
  eneo: Eneo,
  providerId: string,
  modelType: ModelType,
  name: string,
  signal?: AbortSignal
): Promise<ProbeOutcome> {
  try {
    const result = await eneo.modelProviders.validateModel(
      { id: providerId },
      { model_name: name, model_type: modelType },
      signal
    );
    if (result.success) return { status: "success" };
    if (result.code === "unsupported_bedrock_region") {
      return { status: "blocked", message: modelRegionAdvice() };
    }
    return {
      status: "warning",
      message: getProviderFailureMessage(result.code) ?? result.error ?? m.model_test_failed()
    };
  } catch (error) {
    return { status: "blocked", message: modelAdminError(error, m.model_test_connection_error()) };
  }
}
