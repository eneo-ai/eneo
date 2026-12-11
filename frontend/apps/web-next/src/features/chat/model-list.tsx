import { Badge } from "@astryxdesign/core/Badge";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Check, Search } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useState } from "react";
import { KEYBOARD } from "@/components/astryx/keyboard-hints";
import { TextInput } from "@/components/astryx/text-input";
import { modelName, vendorLabel } from "@/components/ai-elements/model-selector";
import { ProviderLogo, modelLogoProvider } from "@/components/ai-elements/provider-logo";
import type { Schema } from "@/lib/api/models";
import { cn } from "@/lib/utils";
import { CHOICE_ROW_CLASS, ChoiceGroup, ChoiceOption } from "./choice-list";
import { ModelInfoButton } from "./model-info";

type CompletionModel = Schema<"CompletionModelPublic">;

/**
 * A list this short is read at a glance: the search and the vendors' headings
 * come with more models than this.
 */
export const SEARCH_FROM = 8;

/** The models whose name or provider holds the search. */
function matching(models: CompletionModel[], search: string): CompletionModel[] {
  const needle = search.trim().toLowerCase();
  if (!needle) return models;
  return models.filter((item) =>
    [modelName(item), item.name, vendorLabel(item, "")].some((text) =>
      text.toLowerCase().includes(needle)
    )
  );
}

/** The models under their vendors, the vendors in alphabetical order. */
function byVendor(models: CompletionModel[], fallback: string): [string, CompletionModel[]][] {
  const groups = new Map<string, CompletionModel[]>();
  for (const model of models) {
    const vendor = vendorLabel(model, fallback);
    const group = groups.get(vendor);
    if (group) group.push(model);
    else groups.set(vendor, [model]);
  }
  return [...groups.entries()].sort((a, b) => a[0].localeCompare(b[0]));
}

/**
 * Scrolls the chosen model into the list's view as the panel opens: with a
 * long list it is often below the edge. A frame later, once the panel is shown
 * and has its height. Attached only while the panel is open, so it runs on
 * each opening: a phone's sheet keeps its list mounted, and scrolled, while closed.
 */
function bringChosenIntoView(list: HTMLDivElement | null) {
  if (!list) return;
  const frame = requestAnimationFrame(() => {
    // The row, not its button: a name that wraps comes into view clear of the fade too.
    list
      .querySelector('[role="radio"][aria-checked="true"]')
      ?.closest("[data-model-row]")
      ?.scrollIntoView({ block: "nearest" });
  });
  return () => cancelAnimationFrame(frame);
}

/**
 * The composer's model list: one row per model with its maker's logo, its name
 * and a check on the chosen one, and beside each row a button that opens the
 * model's details without choosing it. From SEARCH_FROM models the list has a
 * search and the vendors as headings. The panel shows the details: next to the
 * list beside the pill, in a sheet of their own over a phone's sheet.
 */
export function ModelList({
  models,
  chosenId,
  onChoose,
  query,
  onQuery,
  infoId,
  infoDomId,
  onToggleInfo,
  stacked,
  open
}: {
  /** Sorted, as they are listed. */
  models: CompletionModel[];
  chosenId: string | null;
  onChoose: (id: string) => void;
  query: string;
  onQuery: (query: string) => void;
  /** The model whose details are open. */
  infoId: string | null;
  /** The id the open details have in the page. */
  infoDomId: string;
  onToggleInfo: (id: string) => void;
  stacked: boolean;
  open: boolean;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const headings = useId();
  const [focusedId, setFocusedId] = useState<string | null>(null);
  // Each opening starts from the chosen model: a phone's sheet keeps the list mounted while closed.
  if (!open && focusedId !== null) setFocusedId(null);

  const label = t("completion_model");
  const searchable = models.length >= SEARCH_FROM;
  const listed = matching(models, query);
  // The list changes without moving focus: say what the search found (WCAG 4.1.3).
  const search = (next: string) => {
    onQuery(next);
    if (!next.trim()) return;
    const found = matching(models, next).length;
    announce(found > 0 ? t("models_found_count", { count: found }) : t("no_models_found"));
  };

  // One row holds the list's tab stop, for its model and its info button alike:
  // the row last focused, else the chosen model's, else the first.
  const tabStopId =
    [focusedId, chosenId].find((id) => id && listed.some((item) => item.id === id)) ??
    listed[0]?.id;

  const row = (item: CompletionModel) => {
    const checked = item.id === chosenId;
    const expanded = item.id === infoId;
    return (
      <div
        key={item.id}
        data-model-row
        // Only a wrapper: its radio and its info button are the group's children.
        role="presentation"
        className="flex items-center gap-0.5"
        onFocus={() => setFocusedId(item.id)}
      >
        <ChoiceOption
          value={item.id}
          checked={checked}
          tabStop={item.id === tabStopId}
          onChoose={() => onChoose(item.id)}
          className={cn(CHOICE_ROW_CLASS, "flex-1")}
        >
          <ProviderLogo provider={modelLogoProvider(item)} />
          {/* The name wraps: an ellipsis would hide what tells two versions apart. The
              mark goes under a name it has no room beside, before the name is broken. */}
          <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-0.5">
            <span className={cn("min-w-0 wrap-anywhere", checked && "font-semibold")}>
              {modelName(item)}
            </span>
            {item.is_org_default && (
              <Badge variant="neutral" label={t("model_picker_org_default")} />
            )}
          </span>
          <Check aria-hidden="true" className={cn("size-4 shrink-0", !checked && "invisible")} />
        </ChoiceOption>
        <ModelInfoButton
          model={item}
          expanded={expanded}
          controls={infoDomId}
          popup={stacked}
          tabStop={item.id === tabStopId}
          onToggle={() => onToggleInfo(item.id)}
        />
      </div>
    );
  };

  return (
    <>
      {searchable && (
        <TextInput
          label={t("search_models_and_providers")}
          isLabelHidden
          placeholder={t("search_models_and_providers")}
          value={query}
          onChange={search}
          startIcon={Search}
          {...KEYBOARD.search}
          hasClear
          size="sm"
          width="100%"
        />
      )}
      <div
        ref={open ? bringChosenIntoView : undefined}
        className={cn(
          "scroll-fade min-h-0 flex-auto overflow-y-auto",
          // Beside the pill, a list with a search keeps its height, so the
          // panel neither shrinks nor moves as the search narrows it.
          !stacked && (searchable ? "h-80" : "max-h-80"),
          // In a short sheet, the list keeps rows to choose from; the sheet scrolls to the levels.
          stacked && "min-h-40"
        )}
      >
        {listed.length > 0 ? (
          <ChoiceGroup label={label} className="flex flex-col">
            {searchable
              ? byVendor(listed, t("model_group_other")).map(([vendor, items], index) => (
                  <div key={vendor} role="group" aria-labelledby={`${headings}-${index}`}>
                    <p
                      id={`${headings}-${index}`}
                      className="text-ax-text-secondary px-2 pt-2 pb-1 text-xs font-medium"
                    >
                      {vendor}
                    </p>
                    {items.map(row)}
                  </div>
                ))
              : listed.map(row)}
          </ChoiceGroup>
        ) : (
          <p className="text-ax-text-secondary px-2 py-2 text-sm">{t("no_models_found")}</p>
        )}
      </div>
    </>
  );
}
