import type {
  CompletionModel,
  ModelKwargCapability,
  ModelKwargs,
  SupportedModelKwargs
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
 * Every reasoning level a model can be sent, from least to most effort: the
 * backend's own list and order (REASONING_EFFORT_LEVELS in
 * model_kwargs_capabilities.py).
 */
export const REASONING_EFFORT_LEVELS = [
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max"
] as const;

export type ReasoningEffortLevel = (typeof REASONING_EFFORT_LEVELS)[number];

/**
 * The levels of several models as one list, from least to most effort, each
 * once. A level with no known name (the API stores any string) comes after
 * the named ones, in the order it was met: there is nothing to rank it by.
 */
export function orderReasoningEfforts(options: Iterable<string>): string[] {
  const named: readonly string[] = REASONING_EFFORT_LEVELS;
  const rank = (option: string) => {
    const index = named.indexOf(option);
    return index < 0 ? named.length : index;
  };
  return [...new Set(options)].sort((a, b) => rank(a) - rank(b));
}

export function getModelKwargOptionLabel(option: string): string {
  switch (option) {
    case "none":
      return m.none();
    case "minimal":
      return m.parameter_option_minimal();
    case "low":
      return m.parameter_option_low();
    case "medium":
      return m.parameter_option_medium();
    case "high":
      return m.parameter_option_high();
    case "xhigh":
      return m.parameter_option_extra_high();
    case "max":
      return m.parameter_option_maximum();
    default:
      return option.replaceAll("_", " ");
  }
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
