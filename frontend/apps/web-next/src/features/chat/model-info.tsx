import { BottomSheet } from "@astryxdesign/core/BottomSheet";
import { IconButton } from "@astryxdesign/core/IconButton";
import { Info, X } from "lucide-react";
import { useFormatter, useTranslations } from "use-intl";
import { Fragment, useEffect, useState } from "react";
import { modelName, vendorLabel } from "@/components/ai-elements/model-selector";
import { ProviderLogo, modelLogoProvider } from "@/components/ai-elements/provider-logo";
import { formatCostPerMillionTokens, formatTokens } from "@/features/ai-models/format-model-stats";
import type { Schema } from "@/lib/api/models";
import { cn } from "@/lib/utils";
import { useFitAbove } from "./composer-panel";

type CompletionModel = Schema<"CompletionModelPublic">;

/** A model row's info button: opens what there is to know about the model, and never chooses it. */
export function ModelInfoButton({
  model,
  expanded,
  controls,
  popup,
  tabStop,
  onToggle
}: {
  model: CompletionModel;
  expanded: boolean;
  /** The id of the open details. */
  controls: string;
  /** In a phone's sheet: the details open in a sheet of their own, over the list. */
  popup: boolean;
  /** Whether Tab stops here: only in the row that holds the list's tab stop. */
  tabStop: boolean;
  onToggle: () => void;
}) {
  const t = useTranslations();
  return (
    <button
      type="button"
      data-model-info={model.id}
      aria-label={t("model_picker_more_about", { model: modelName(model) })}
      aria-haspopup={popup ? "dialog" : undefined}
      aria-expanded={expanded}
      aria-controls={expanded ? controls : undefined}
      tabIndex={tabStop ? 0 : -1}
      onClick={onToggle}
      className="text-ax-text-secondary hover:bg-ax-hover hover:text-ax-text aria-expanded:bg-ax-selected aria-expanded:text-ax-text focus-visible:outline-ring rounded-ax-inner grid size-7 shrink-0 place-items-center focus-visible:outline-2 focus-visible:-outline-offset-2 pointer-coarse:size-11"
    >
      <Info aria-hidden="true" className="size-4" />
    </button>
  );
}

/**
 * What there is to know about a model, the administrator's own description
 * first: what the model is for. Then where it runs, how much it reads, what it
 * can and cannot do, and its prices where the organisation shows them.
 */
function ModelFacts({
  model,
  showPricing,
  withVendor
}: {
  model: CompletionModel;
  showPricing: boolean;
  /** The vendor as a fact, where no heading above says it. */
  withVendor: boolean;
}) {
  const t = useTranslations();
  const format = useFormatter();
  const description = model.description?.trim();

  const abilities: [boolean, string][] = [
    [model.vision, t("model_picker_ability_images")],
    [model.reasoning, t("model_picker_ability_reasoning")],
    [model.supports_tool_calling ?? false, t("model_picker_ability_tools")]
  ];
  const abilityList = (able: boolean) => {
    const names = abilities.filter(([has]) => has === able).map(([, name]) => name);
    if (names.length === 0) return null;
    const text = format.list(names, { type: "conjunction" });
    return text.charAt(0).toLocaleUpperCase() + text.slice(1);
  };

  const hostingKey = `hosting_${model.hosting}`;
  const hosting = model.hosting ? (t.has(hostingKey) ? t(hostingKey) : model.hosting) : null;
  const input = formatCostPerMillionTokens(model.input_cost_per_token);
  const output = formatCostPerMillionTokens(model.output_cost_per_token);

  const facts: [string, string | null][] = [
    [t("provider"), withVendor ? vendorLabel(model, t("model_group_other")) : null],
    [t("model_picker_hosted_in"), hosting],
    [
      t("model_picker_context"),
      model.max_input_tokens > 0
        ? t("model_picker_context_tokens", { tokens: formatTokens(model.max_input_tokens) })
        : null
    ],
    [t("model_picker_can"), abilityList(true)],
    [t("model_picker_cannot"), abilityList(false)],
    [
      t("model_picker_price"),
      showPricing && (input || output)
        ? t("model_picker_price_value", { input: input ?? "–", output: output ?? "–" })
        : null
    ]
  ];

  return (
    <>
      <p
        className={cn(
          "text-sm leading-relaxed whitespace-pre-line",
          !description && "text-ax-text-secondary"
        )}
      >
        {description || t("model_picker_no_description")}
      </p>
      <dl className="border-ax-border grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 border-t pt-3 text-[13px]">
        {facts.map(
          ([term, value]) =>
            value && (
              <Fragment key={term}>
                <dt className="text-ax-text-secondary">{term}</dt>
                <dd>{value}</dd>
              </Fragment>
            )
        )}
      </dl>
    </>
  );
}

/**
 * A pinned model's details, shown in its panel as they are: it has no list to
 * open them from.
 */
export function ModelInfo(props: { model: CompletionModel; showPricing: boolean }) {
  return <ModelFacts {...props} withVendor />;
}

/**
 * The model's name over its vendor, which heads its details, with its maker's
 * logo as the model's row and the pill have it.
 */
function ModelInfoHeading({ model }: { model: CompletionModel }) {
  const t = useTranslations();
  const vendor = vendorLabel(model, t("model_group_other"));
  return (
    <div className="flex min-w-0 items-start gap-2">
      {/* Beside the name's first line, also when the name wraps. */}
      <ProviderLogo provider={modelLogoProvider(model)} className="mt-0.5" />
      <div className="flex min-w-0 flex-col gap-0.5">
        <p className="text-sm font-semibold wrap-anywhere">{modelName(model)}</p>
        <p className="text-ax-text-secondary text-[13px]">
          {model.is_org_default ? t("model_picker_vendor_org_default", { vendor }) : vendor}
        </p>
      </div>
    </div>
  );
}

/**
 * A model's details beside the list, in the popover. They follow the whole
 * list in the page, far from the button that opened them, so focus moves here
 * and a screen reader starts reading at the model's name; Escape gives focus
 * back to the button. Kept within the room above the pill, as the list is.
 */
export function ModelInfoCard({
  id,
  model,
  showPricing,
  anchor
}: {
  id: string;
  model: CompletionModel;
  showPricing: boolean;
  anchor?: HTMLElement | null;
}) {
  const t = useTranslations();
  const card = useFitAbove(anchor);
  useEffect(() => {
    card.current?.focus();
  }, [card]);
  return (
    <div
      ref={card}
      id={id}
      role="group"
      aria-label={t("model_picker_about", { model: modelName(model) })}
      tabIndex={-1}
      // The ring is drawn outside, in the popover's own padding: inside, it ran through the text's first letters.
      className="border-ax-border focus-visible:outline-ring me-3 flex w-[260px] shrink-0 flex-col gap-3 overflow-y-auto border-e pe-3 focus-visible:outline-2 focus-visible:outline-offset-2"
    >
      <ModelInfoHeading model={model} />
      <ModelFacts model={model} showPricing={showPricing} withVendor={false} />
    </div>
  );
}

/**
 * A model's details in a sheet of their own, over a phone's list sheet: there
 * is no room beside the list, and under their row they pushed the rows below
 * out of view. The list stays beneath as it was, and closing the details gives
 * focus back to the button that opened them (Astryx's sheet stack does both).
 * Rendered in the list sheet's content, so it leaves with that sheet.
 */
export function ModelInfoSheet({
  id,
  model,
  showPricing,
  onClose
}: {
  id: string;
  /** The model whose details are open; null while they are closed. */
  model: CompletionModel | null;
  showPricing: boolean;
  onClose: () => void;
}) {
  const t = useTranslations();
  // The sheet slides away with the details it showed, not emptied.
  const [shown, setShown] = useState(model);
  if (model && model !== shown) setShown(model);
  if (!shown) return null;
  return (
    <BottomSheet
      isOpen={model !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      label={t("model_picker_about", { model: modelName(shown) })}
      height="hug"
      padding={0}
    >
      <div id={id} className="flex flex-col gap-3 p-4">
        <div className="flex items-start justify-between gap-3">
          <ModelInfoHeading model={shown} />
          <IconButton
            label={t("close")}
            icon={<X aria-hidden="true" />}
            variant="ghost"
            onClick={onClose}
          />
        </div>
        <ModelFacts model={shown} showPricing={showPricing} withVendor={false} />
      </div>
    </BottomSheet>
  );
}
