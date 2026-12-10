import type { Schema } from "@/lib/api/models";

type Translate = (key: string) => string;

type ModelWithKwargs = {
  supported_model_kwargs?: Schema<"SupportedModelKwargs"> | null;
} | null;

/**
 * The reasoning-effort levels a model offers as a choice (its
 * `supported_model_kwargs.reasoning_effort` capability with a select
 * control); empty when the model has no reasoning or takes no level.
 */
export function reasoningEffortOptions(model: ModelWithKwargs | undefined): string[] {
  const capability = model?.supported_model_kwargs?.reasoning_effort;
  return capability?.supported && capability.control === "select" ? (capability.options ?? []) : [];
}

/**
 * The level in force: the user's stored pick when the model offers it, else
 * the organisation policy's default when the model offers that, else null
 * (the model's own default behaviour).
 */
export function effectiveReasoningEffort({
  stored,
  policyDefault,
  options
}: {
  stored: string | null | undefined;
  policyDefault: string | null | undefined;
  options: string[];
}): string | null {
  if (stored && options.includes(stored)) return stored;
  if (policyDefault && options.includes(policyDefault)) return policyDefault;
  return null;
}

/**
 * A level the API takes when an administrator sets a model's levels: the
 * backend's own list (REASONING_EFFORT_LEVELS in model_kwargs_capabilities.py),
 * by way of the generated schema.
 */
type ApiReasoningLevel = NonNullable<
  Schema<"TenantCompletionModelCreate">["reasoning_effort_options"]
>[number];

/**
 * The name of each level the app knows, written from least to most effort.
 * Keyed by the API's levels, so the type check fails here when the backend
 * gains or loses a level and this list has not followed. A model can still
 * offer a level that is not here (LiteLLM's registry may list a newer one):
 * it is shown as it is written, after the named ones.
 */
const OPTION_KEY: Record<ApiReasoningLevel, string> = {
  none: "none",
  minimal: "parameter_option_minimal",
  low: "parameter_option_low",
  medium: "parameter_option_medium",
  high: "parameter_option_high",
  xhigh: "parameter_option_extra_high",
  max: "parameter_option_maximum"
};

/** Every level a model can be sent, from least to most effort. */
export const REASONING_EFFORT_LEVELS = Object.keys(OPTION_KEY) as ApiReasoningLevel[];

/**
 * The levels of several models as one list, from least to most effort, each
 * once. A level the app has no name for comes after the named ones, in the
 * order it was met: there is nothing to rank it by.
 */
export function orderedReasoningEfforts(options: Iterable<string>): string[] {
  const named: readonly string[] = REASONING_EFFORT_LEVELS;
  const rank = (option: string) => {
    const index = named.indexOf(option);
    return index < 0 ? named.length : index;
  };
  return [...new Set(options)].sort((a, b) => rank(a) - rank(b));
}

/**
 * The translated name of a level ("Hög"); an unknown level is shown as it is
 * written. Verbosity's levels carry the same names, so its options use this too.
 */
export function reasoningEffortLabel(option: string, t: Translate): string {
  // Own names only: "constructor" is not a level.
  return Object.hasOwn(OPTION_KEY, option)
    ? t(OPTION_KEY[option as ApiReasoningLevel])
    : option.replaceAll("_", " ");
}

/** The widest the needle turns from straight up, in degrees. */
const NEEDLE_SWEEP = 105;

/** Where each level the app knows by name points: the three every model has are spread widest. */
const NEEDLE_ANGLE: Record<ApiReasoningLevel, number> = {
  none: -NEEDLE_SWEEP,
  minimal: -75,
  low: -45,
  medium: 0,
  high: 45,
  xhigh: 75,
  max: NEEDLE_SWEEP
};

/**
 * Where the gauge's needle points for a level, in degrees from straight up:
 * left of it for less effort, right of it for more. Models offer different
 * levels (three, or up to seven) under the same names, so a named level
 * points the same way for every model: "high" is one picture, whether it is a
 * model's top level or its fourth of six. A level the app has no name for is
 * placed by where it stands among the model's own levels, which are listed from
 * least to most effort. Null without a level.
 */
export function reasoningNeedleAngle(level: string | null, options: string[]): number | null {
  if (!level) return null;
  if (Object.hasOwn(NEEDLE_ANGLE, level)) return NEEDLE_ANGLE[level as ApiReasoningLevel];
  const index = options.indexOf(level);
  if (index < 0 || options.length < 2) return 0;
  return (index / (options.length - 1)) * 2 * NEEDLE_SWEEP - NEEDLE_SWEEP;
}
