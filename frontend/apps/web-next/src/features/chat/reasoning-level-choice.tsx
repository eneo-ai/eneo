import { Check } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId } from "react";
import { cn } from "@/lib/utils";
import { CHOICE_ROW_CLASS, ChoiceGroup, ChoiceOption } from "./choice-list";
import { reasoningEffortLabel } from "./reasoning-effort";
import { ReasoningGauge } from "./reasoning-gauge";

const DEFAULT_LEVEL = "default";

/**
 * The reasoning level of the chosen model: "Standard", which follows the
 * organisation's level (or the model's own where the organisation sets none),
 * and the levels the model offers. Rows in the level's own menu beside its
 * pill; in a phone's sheet, under the model list, options that wrap, so eight
 * levels take two lines and not eight rows. A model without levels says so.
 */
export function ReasoningLevelChoice({
  stacked,
  levels,
  ownLevel,
  policyLevel,
  needleAngle = null,
  onChoose
}: {
  stacked: boolean;
  /** The levels the chosen model offers. */
  levels: string[];
  /** The account's own level, when the model offers it. */
  ownLevel: string | null;
  /** The organisation's default, when the model offers it. */
  policyLevel: string | null;
  /** In the sheet, where no pill shows it: where the gauge's needle points. */
  needleAngle?: number | null;
  /** Called with the level, or null for the default. */
  onChoose: (level: string | null) => void;
}) {
  const t = useTranslations();
  const heading = useId();
  const title = (
    <p
      id={heading}
      className={cn("flex items-center gap-1.5 text-sm font-medium", !stacked && "px-2")}
    >
      {/* The sheet stays open between choices: the needle answers each one. */}
      {stacked && levels.length > 0 && (
        <ReasoningGauge angle={needleAngle} className="text-ax-text-secondary" />
      )}
      {t("reasoning_effort")}
    </p>
  );

  if (levels.length === 0) {
    return (
      <>
        {title}
        <p className={cn("text-ax-text-secondary text-xs", !stacked && "px-2")}>
          {t("reasoning_effort_not_offered")}
        </p>
      </>
    );
  }

  const chosen = ownLevel ?? DEFAULT_LEVEL;
  const policyText = policyLevel ? reasoningEffortLabel(policyLevel, t) : null;
  const options = [DEFAULT_LEVEL, ...levels].map((option) => ({
    option,
    checked: option === chosen,
    text: option === DEFAULT_LEVEL ? t("default_behavior") : reasoningEffortLabel(option, t),
    // The default is saved as no level of one's own, so it follows the organisation's.
    choose: () => onChoose(option === DEFAULT_LEVEL ? null : option)
  }));
  const help = <p className="text-ax-text-secondary text-xs">{t("model_picker_level_help")}</p>;

  if (stacked) {
    return (
      <>
        <div className="flex flex-wrap items-center justify-between gap-x-3">
          {title}
          {policyText && (
            <p className="text-ax-text-secondary text-xs">
              {t("model_picker_level_default_is", { level: policyText })}
            </p>
          )}
        </div>
        <ChoiceGroup labelledBy={heading} wraps className="flex flex-wrap gap-2">
          {options.map(({ option, checked, text, choose }) => (
            <ChoiceOption
              key={option}
              value={option}
              checked={checked}
              onChoose={choose}
              className="border-ax-border-control hover:bg-ax-hover aria-checked:bg-ax-selected inline-flex h-9 items-center gap-1.5 rounded-full border px-3 text-[13px] font-medium aria-checked:font-semibold pointer-coarse:h-11"
            >
              {/* The check, not the fill alone, says which one is chosen. */}
              {checked && <Check aria-hidden="true" className="size-3.5 shrink-0" />}
              {text}
            </ChoiceOption>
          ))}
        </ChoiceGroup>
        {help}
      </>
    );
  }

  return (
    <>
      {title}
      <ChoiceGroup labelledBy={heading} className="flex flex-col">
        {options.map(({ option, checked, text, choose }) => (
          <ChoiceOption
            key={option}
            value={option}
            checked={checked}
            onChoose={choose}
            className={cn(CHOICE_ROW_CLASS, "w-full")}
          >
            <span className="flex min-w-0 flex-1 flex-col">
              <span className={cn(checked && "font-semibold")}>{text}</span>
              {option === DEFAULT_LEVEL && (
                <span className="text-ax-text-secondary text-xs">
                  {policyText
                    ? t("model_picker_level_org_now", { level: policyText })
                    : t("model_picker_level_model_own")}
                </span>
              )}
            </span>
            <Check aria-hidden="true" className={cn("size-4 shrink-0", !checked && "invisible")} />
          </ChoiceOption>
        ))}
      </ChoiceGroup>
      <div className="border-ax-border mt-1 border-t px-2 pt-2">{help}</div>
    </>
  );
}
