import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { useTranslations } from "use-intl";
import {
  REASONING_EFFORT_LEVELS,
  reasoningEffortLabel,
  reasoningEffortOptions
} from "@/features/chat/reasoning-effort";
import type { Schema } from "@/lib/api/models";

export type ReasoningLevel = (typeof REASONING_EFFORT_LEVELS)[number];

/** The level names Eneo has among `options`, from least to most effort. */
export function namedReasoningLevels(options: readonly string[] | undefined): ReasoningLevel[] {
  return REASONING_EFFORT_LEVELS.filter((level) => options?.includes(level));
}

type ModelWithKwargs = { supported_model_kwargs?: Schema<"SupportedModelKwargs"> | null };

export type StoredReasoningLevels = { levels: ReasoningLevel[]; isOwn: boolean };

/** What a model being added has stored: nothing yet. */
export const NO_STORED_REASONING_LEVELS: StoredReasoningLevels = { levels: [], isOwn: false };

/** The levels a model offers today, and whether an administrator set them by hand. */
export function storedReasoningLevels(model: ModelWithKwargs): StoredReasoningLevels {
  return {
    levels: namedReasoningLevels(reasoningEffortOptions(model)),
    isOwn: model.supported_model_kwargs?.reasoning_effort?.manual === true
  };
}

/**
 * What a save says about a model's levels. Nothing for a model that does not
 * reason (the backend drops levels set by hand with the flag) and nothing when
 * they are as `stored` has them: a save of something else must not write back
 * levels that were changed elsewhere meanwhile. `null` gives levels set by
 * hand back to Eneo.
 */
export function reasoningLevelsPatch({
  reasoning,
  own,
  levels,
  stored
}: {
  reasoning: boolean;
  own: boolean;
  levels: ReasoningLevel[];
  stored: StoredReasoningLevels;
}): { reasoning_effort_options?: ReasoningLevel[] | null } {
  if (!reasoning) return {};
  if (!own) return stored.isOwn ? { reasoning_effort_options: null } : {};
  // Both lists are in effort order.
  const untouched = stored.isOwn && levels.join() === stored.levels.join();
  return untouched ? {} : { reasoning_effort_options: levels };
}

/** The levels a model takes, to tick: each with the word it is sent as. */
export function ReasoningLevelList({
  value,
  onChange,
  isDisabled
}: {
  value: ReasoningLevel[];
  onChange: (levels: ReasoningLevel[]) => void;
  isDisabled?: boolean;
}) {
  const t = useTranslations();
  return (
    <CheckboxList
      label={t("model_reasoning_levels_label")}
      description={
        value.length > 0 ? t("model_reasoning_levels_hint") : t("model_reasoning_levels_none")
      }
      value={value}
      onChange={(next) => onChange(REASONING_EFFORT_LEVELS.filter((level) => next.includes(level)))}
      isDisabled={isDisabled}
      density="compact"
    >
      {REASONING_EFFORT_LEVELS.map((level) => (
        <CheckboxListItem
          key={level}
          value={level}
          label={reasoningEffortLabel(level, t)}
          description={<code>{level}</code>}
        />
      ))}
    </CheckboxList>
  );
}
