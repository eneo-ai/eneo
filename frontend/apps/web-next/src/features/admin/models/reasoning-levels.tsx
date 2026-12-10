import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { useTranslations } from "use-intl";
import {
  REASONING_EFFORT_LEVELS,
  reasoningEffortLabel,
  reasoningEffortOptions
} from "@/features/chat/reasoning-effort";
import type { Schema } from "@/lib/api/models";

export type ReasoningLevel = (typeof REASONING_EFFORT_LEVELS)[number];

/** What Eneo gives a reasoning model it cannot look up: the three levels every server knows. */
export const FALLBACK_REASONING_LEVELS: ReasoningLevel[] = ["low", "medium", "high"];

type ModelWithKwargs = { supported_model_kwargs?: Schema<"SupportedModelKwargs"> | null };

/** The levels a model offers today, and whether an administrator set them by hand. */
export function storedReasoningLevels(model: ModelWithKwargs): {
  levels: ReasoningLevel[];
  isOwn: boolean;
} {
  const options = reasoningEffortOptions(model);
  return {
    levels: REASONING_EFFORT_LEVELS.filter((level) => options.includes(level)),
    isOwn: model.supported_model_kwargs?.reasoning_effort?.manual === true
  };
}

/**
 * What a save says about a model's levels. Nothing for a model that does not
 * reason (the backend drops levels set by hand with the flag) and nothing when
 * the levels are left to Eneo, as they were; `null` gives levels set by hand
 * back to Eneo.
 */
export function reasoningLevelsPatch({
  reasoning,
  own,
  levels,
  wasOwn
}: {
  reasoning: boolean;
  own: boolean;
  levels: ReasoningLevel[];
  wasOwn: boolean;
}): { reasoning_effort_options?: ReasoningLevel[] | null } {
  if (!reasoning) return {};
  if (own) return { reasoning_effort_options: levels };
  return wasOwn ? { reasoning_effort_options: null } : {};
}

/** The levels a model takes, to tick: each with the word it is sent as. */
export function ReasoningLevelList({
  value,
  onChange
}: {
  value: ReasoningLevel[];
  onChange: (levels: ReasoningLevel[]) => void;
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
