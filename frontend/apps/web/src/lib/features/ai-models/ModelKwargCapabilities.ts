import type {
  CompletionModel,
  ModelKwargCapability,
  ModelKwargs,
  SupportedModelKwargs,
  TenantCompletionModelUpdate
} from "@eneo/eneo-js";
import { m } from "$lib/paraglide/messages";

export type { ModelKwargCapability, SupportedModelKwargs };

export type ModelKwargName = keyof Pick<
  ModelKwargs,
  | "temperature"
  | "top_p"
  | "reasoning_effort"
  | "verbosity"
  | "presence_penalty"
  | "frequency_penalty"
  | "top_k"
>;

export type CompletionModelWithSupportedKwargs = Partial<CompletionModel> & {
  supported_model_kwargs?: SupportedModelKwargs | null;
};

export const modelSpecificKwargNames = [
  "reasoning_effort",
  "verbosity",
  "top_p",
  "presence_penalty",
  "frequency_penalty",
  "top_k"
] as const satisfies readonly ModelKwargName[];

export const configurableModelKwargNames = [
  "temperature",
  ...modelSpecificKwargNames
] as const satisfies readonly ModelKwargName[];

export function getModelKwargCapability(
  model: CompletionModelWithSupportedKwargs | null | undefined,
  kwargName: ModelKwargName
): ModelKwargCapability | null {
  return model?.supported_model_kwargs?.[kwargName] ?? null;
}

export function supportsModelKwarg(
  model: CompletionModelWithSupportedKwargs | null | undefined,
  kwargName: ModelKwargName
): boolean {
  return getModelKwargCapability(model, kwargName)?.supported === true;
}

export function supportsBehaviorPresets(
  model: CompletionModelWithSupportedKwargs | null | undefined
): boolean {
  return supportsModelKwarg(model, "temperature");
}

export function getModelSpecificKwargNames(
  model: CompletionModelWithSupportedKwargs | null | undefined
): ModelKwargName[] {
  return modelSpecificKwargNames.filter((kwargName) => supportsModelKwarg(model, kwargName));
}

export function hasModelSpecificSettings(
  model: CompletionModelWithSupportedKwargs | null | undefined
): boolean {
  return getModelSpecificKwargNames(model).length > 0;
}

export function shouldShowModelSpecificParametersInfo(
  model: CompletionModelWithSupportedKwargs | null | undefined
): boolean {
  return !supportsBehaviorPresets(model) && hasModelSpecificSettings(model);
}

/**
 * A level the API takes when an administrator sets a model's levels: the
 * backend's own list (REASONING_EFFORT_LEVELS in model_kwargs_capabilities.py),
 * by way of the generated schema.
 */
export type ReasoningEffortLevel = NonNullable<
  TenantCompletionModelUpdate["reasoning_effort_options"]
>[number];

/**
 * The name of each level the app knows, written from least to most effort.
 * Keyed by the API's levels, so the type check fails here when the backend
 * gains or loses a level and this list has not followed. A model can still
 * offer a level that is not here (LiteLLM's registry may list a newer one):
 * it is shown as it is written, after the named ones.
 */
const REASONING_EFFORT_LABELS: Record<ReasoningEffortLevel, () => string> = {
  none: () => m.none(),
  minimal: () => m.parameter_option_minimal(),
  low: () => m.parameter_option_low(),
  medium: () => m.parameter_option_medium(),
  high: () => m.parameter_option_high(),
  xhigh: () => m.parameter_option_extra_high(),
  max: () => m.parameter_option_maximum()
};

/** Every reasoning level a model can be sent, from least to most effort. */
export const REASONING_EFFORT_LEVELS = Object.keys(
  REASONING_EFFORT_LABELS
) as ReasoningEffortLevel[];

/**
 * The levels of several models as one list, from least to most effort, each
 * once. A level the app has no name for comes after the named ones, in the
 * order it was met: there is nothing to rank it by.
 */
export function orderReasoningEfforts(options: Iterable<string>): string[] {
  const named: readonly string[] = REASONING_EFFORT_LEVELS;
  const rank = (option: string) => {
    const index = named.indexOf(option);
    return index < 0 ? named.length : index;
  };
  return [...new Set(options)].sort((a, b) => rank(a) - rank(b));
}

/** The translated name of a level; a level the app has no name for is shown as it is written. */
export function getModelKwargOptionLabel(option: string): string {
  // Own names only: "constructor" is not a level.
  return Object.hasOwn(REASONING_EFFORT_LABELS, option)
    ? REASONING_EFFORT_LABELS[option as ReasoningEffortLevel]()
    : option.replaceAll("_", " ");
}

export function filterSupportedModelKwargs(
  kwArgs: ModelKwargs | null | undefined,
  model: CompletionModelWithSupportedKwargs | null | undefined
): ModelKwargs {
  const filteredKwargs = { ...(kwArgs ?? {}) };

  for (const kwargName of configurableModelKwargNames) {
    if (!supportsModelKwarg(model, kwargName)) {
      delete filteredKwargs[kwargName];
    }
  }

  return filteredKwargs;
}
