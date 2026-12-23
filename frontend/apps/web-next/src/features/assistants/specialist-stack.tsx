import { Popover } from "@astryxdesign/core/Popover";
import { useTranslations } from "use-intl";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { iconUrl } from "@/components/composites/icon-field";
import Link from "@/lib/link";
import type { AssistantSparse } from "./assistants";

export type StackedSpecialist = Pick<AssistantSparse, "id" | "name" | "icon_id"> & {
  /** The specialist's own chat. */
  href: string;
};

/**
 * The specialists an assistant consults as overlapping tiles, each in its own
 * colour, then "+n" for the ones that do not fit: the stack keeps its width
 * however many there are. It is a button that opens the whole list, each
 * specialist by name and a link to its own chat.
 */
export function SpecialistStack({
  owner,
  specialists,
  slots
}: {
  /** The assistant that consults them, for the button's and the list's name. */
  owner: string;
  specialists: StackedSpecialist[];
  /** How many tiles fit, the "+n" tile included. */
  slots: number;
}) {
  const t = useTranslations();
  if (specialists.length === 0) return null;
  const shown =
    specialists.length > slots ? specialists.slice(0, Math.max(slots - 1, 1)) : specialists;
  const hidden = specialists.length - shown.length;
  const title = t("assistant_specialists_consulted_by", { name: owner });

  return (
    <Popover
      label={title}
      closeButtonLabel={t("close")}
      placement="below"
      alignment="end"
      width={288}
      padding={0}
      presentation="adaptive"
      content={
        // Half a row shows at the fold, so a long list reads as one that scrolls.
        <div className="flex max-h-[19rem] flex-col">
          <p className="text-ax-text-secondary px-3 pt-3 pb-1.5 text-xs font-semibold">{title}</p>
          <ul className="flex min-h-0 flex-col overflow-y-auto px-1.5 pb-1.5">
            {specialists.map((specialist) => (
              <li key={specialist.id}>
                <Link
                  href={specialist.href}
                  className="text-ax-text hover:bg-ax-muted focus-visible:outline-ring rounded-ax-inner flex min-h-9 items-center gap-2 px-1.5 py-1 text-sm font-medium focus-visible:outline-2 focus-visible:-outline-offset-2 pointer-coarse:min-h-11"
                >
                  <EntityAvatar
                    id={specialist.id}
                    name={specialist.name}
                    src={iconUrl(specialist.icon_id)}
                    size="sm"
                  />
                  <span className="truncate">{specialist.name}</span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      }
    >
      <button
        type="button"
        aria-label={t("assistant_show_specialists", { name: owner })}
        className="focus-visible:outline-ring rounded-ax-inner hover:outline-ax-border-strong relative flex shrink-0 cursor-pointer items-center ps-2 hover:outline-2 hover:outline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:after:absolute pointer-coarse:after:-inset-2 pointer-coarse:after:content-['']"
      >
        {shown.map((specialist) => (
          <EntityAvatar
            key={specialist.id}
            id={specialist.id}
            name={specialist.name}
            src={iconUrl(specialist.icon_id)}
            size="sm"
            className="border-ax-card -ms-2 box-content border-2"
          />
        ))}
        {hidden > 0 ? (
          <span
            aria-hidden="true"
            className="border-ax-card bg-ax-muted text-ax-text-secondary rounded-ax-inner -ms-2 box-content inline-flex h-6 min-w-6 items-center justify-center border-2 px-0.5 text-[0.625rem] leading-none font-semibold tabular-nums"
          >
            +{hidden}
          </span>
        ) : null}
      </button>
    </Popover>
  );
}
