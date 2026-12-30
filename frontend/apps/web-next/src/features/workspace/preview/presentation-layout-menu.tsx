import { DropdownMenu, DropdownMenuItem } from "@astryxdesign/core/DropdownMenu";
import { Check } from "lucide-react";
import { useTranslations } from "use-intl";

type Layout = { id: string; name: string };

type Props = {
  /** The template's layouts, as the presentation lists them. */
  layouts: Layout[];
  /** The layout the slide uses now. */
  current: Layout;
  onChoose: (layout: Layout) => void;
};

/** The slide's layout, and the others of the template to ask for. */
export function PresentationLayoutMenu({ layouts, current, onChoose }: Props) {
  const t = useTranslations();
  return (
    <div>
      <DropdownMenu
        placement="below"
        alignment="start"
        menuWidth={320}
        menuMaxHeight={360}
        hasChevron
        button={{
          label: `${t("presentation_layout")}: ${current.name}`,
          variant: "ghost",
          size: "sm"
        }}
        header={
          // The menu is as wide as its layouts' names: the hint wraps
          // inside that width and never widens the menu past the panel.
          <p className="text-ax-text-secondary w-0 min-w-full px-3 py-2 text-sm">
            {t("presentation_layout_menu_hint")}
          </p>
        }
      >
        {layouts.map((layout) => {
          const isCurrent = layout.id === current.id;
          return (
            <DropdownMenuItem
              key={layout.id}
              icon={
                isCurrent ? (
                  <Check className="size-4" />
                ) : (
                  <span className="size-4" aria-hidden="true" />
                )
              }
              label={layout.name}
              description={isCurrent ? t("presentation_layout_current") : undefined}
              isDisabled={isCurrent}
              onClick={() => onChoose(layout)}
            />
          );
        })}
      </DropdownMenu>
    </div>
  );
}
