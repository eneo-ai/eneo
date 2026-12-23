import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { List, ListItem } from "@astryxdesign/core/List";
import { Text } from "@astryxdesign/core/Text";
import { ChevronRight } from "lucide-react";
import { createContext, use, useRef } from "react";
import { useFocusAcrossLayouts } from "@/lib/hooks/use-focus-across-layouts";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { cn } from "@/lib/utils";

/**
 * Grid for cards: as many columns as the room takes, each at least 17rem,
 * so the page's own width decides (a SideNav beside it narrows it), not the
 * window.
 */
export const RESOURCE_GRID_CLASS =
  "grid gap-3 grid-cols-[repeat(auto-fill,minmax(min(100%,17rem),1fr))]";

type ResourceLayout = "cards" | "rows";
const ResourceLayoutContext = createContext<ResourceLayout>("cards");

/** Whether the collection around shows rows (a phone) or cards. */
export function useResourceLayout(): ResourceLayout {
  return use(ResourceLayoutContext);
}

/**
 * A collection of resources (decision 9): list rows on a phone, held either
 * way, cards otherwise (from 768 px). Its children are `ResourceCard`s (or
 * items that read `useResourceLayout`); each renders its own list item.
 * `trailing` (a create card) follows the cards, or the rows.
 *
 * Changing between the two (a phone turned) replaces every item, and an open
 * menu or dialog with it: the focus they had goes to the same resource's link
 * in the new layout (useFocusAcrossLayouts).
 */
export function ResourceCollection({
  children,
  trailing,
  gridClassName = RESOURCE_GRID_CLASS,
  desktopList
}: {
  children: React.ReactNode;
  trailing?: React.ReactNode;
  gridClassName?: string;
  /** Optional table for a chosen desktop List view; phones keep their resource rows. */
  desktopList?: React.ReactNode;
}) {
  const phone = usePhoneScreen();
  const box = useRef<HTMLDivElement>(null);
  const layout = phone ? "phone" : desktopList ? "table" : "cards";
  useFocusAcrossLayouts(box, layout);

  return (
    <div ref={box} className="contents">
      {phone ? (
        <div className="flex flex-col gap-3">
          <ResourceLayoutContext value="rows">
            <List hasDividers edge="outset">
              {children}
            </List>
          </ResourceLayoutContext>
          {trailing}
        </div>
      ) : desktopList ? (
        desktopList
      ) : (
        <ResourceLayoutContext value="cards">
          <ul className={gridClassName}>
            {children}
            {trailing ? <li className="min-w-0">{trailing}</li> : null}
          </ul>
        </ResourceLayoutContext>
      )}
    </div>
  );
}

/**
 * A metadata token: plain text, or text with a leading glyph. `emphasis` marks
 * the one token that sets a resource apart from its neighbours.
 */
export type ResourceMeta = string | { label: string; icon?: React.ReactNode; emphasis?: boolean };

function metaLabel(token: ResourceMeta): string {
  return typeof token === "string" ? token : token.label;
}

export type ResourceCardProps = {
  /** The resource's main view (chat, run page, playground). */
  href: string;
  /** Visible title; also the accessible name of the card's link. */
  name: string;
  /** Leading tile, usually an `EntityAvatar`. Decorative next to the name. */
  tile: React.ReactNode;
  /** Status beside the tile, e.g. `<StatusLabel status="success" label="Publicerad" />`. */
  status?: React.ReactNode;
  /** A small picture at the end of the tile's line (cards only), e.g. a stack of tiles. */
  aside?: React.ReactNode;
  /** At most two lines; when clamped, hovering shows the full text. */
  description?: React.ReactNode;
  /** Short metadata tokens under the description (model name, counts). */
  meta?: readonly ResourceMeta[];
  /** A menu trigger in the top corner. */
  actions?: React.ReactNode;
  className?: string;
};

/**
 * An assistant, app, service or space in a `ResourceCollection`, as a list
 * item of its own.
 *
 * As a card: tile and status on top, then the name, a clamped description
 * and metadata tokens. The whole card is one link (Astryx ClickableCard: a
 * named link inside, the surface clickable too). The actions sit on top of
 * the card as a sibling, not inside it: the legacy action menus render
 * portalled dialogs as their React children, and a click inside a portal
 * bubbles through the React tree, so inside ClickableCard a click on a
 * dialog's text would open the card's link.
 *
 * As a row (a phone): the tile, the name, then the status with the description
 * beside it, or the tokens where there is no description: two lines to a row.
 * What cannot fit beside the status at large text wraps under it. The tokens
 * of a row with a description take a line of their own. The menu at the end,
 * or a chevron where there is none (a menu with nothing the user may do
 * renders nothing). The whole row is the link (globals.css, section 12b), the
 * menu above it.
 */
export function ResourceCard({
  href,
  name,
  tile,
  status,
  aside,
  description,
  meta,
  actions,
  className
}: ResourceCardProps) {
  const layout = useResourceLayout();

  if (layout === "rows") {
    const metaLine = meta?.length ? meta.map(metaLabel).join(" · ") : null;
    const beside = description || metaLine;
    return (
      <ListItem
        href={href}
        className={className}
        label={<span className="block truncate font-semibold">{name}</span>}
        description={
          status || beside ? (
            <span className="flex min-w-0 flex-col">
              <span className="flex min-w-0 flex-wrap items-center gap-x-2">
                {status ? (
                  <span className="flex max-w-full min-w-0 [&>span]:min-w-0 [&>span]:font-normal [&>span>span:last-child]:truncate">
                    {status}
                  </span>
                ) : null}
                {beside ? (
                  <span
                    className={cn(
                      "min-w-[min(100%,8rem)] flex-1 truncate",
                      !description && "tabular-nums"
                    )}
                  >
                    {beside}
                  </span>
                ) : null}
              </span>
              {description && metaLine ? (
                <span className="truncate tabular-nums">{metaLine}</span>
              ) : null}
            </span>
          ) : undefined
        }
        startContent={tile}
        endContent={
          <span className="flex items-center">
            <span className="peer contents">{actions}</span>
            <ChevronRight
              aria-hidden="true"
              className="text-ax-text-secondary hidden size-4 peer-empty:block"
            />
          </span>
        }
      />
    );
  }

  return (
    <li className="min-w-0">
      <div className={cn("relative h-full min-w-0", className)}>
        <ClickableCard
          href={href}
          label={name}
          padding={4}
          elevation="low"
          className="flex h-full min-w-0 flex-col gap-3"
        >
          <div className={cn("flex min-h-9 items-start gap-3", actions ? "pe-10" : null)}>
            {tile}
            {status || aside ? (
              <div className="ms-auto flex min-h-9 min-w-0 items-center gap-2">
                {aside}
                {status}
              </div>
            ) : null}
          </div>
          <div className="flex min-w-0 flex-col gap-1">
            <Text type="body" weight="bold" wordBreak="break-word">
              {name}
            </Text>
            {description ? (
              <Text as="p" type="body" color="secondary" maxLines={2}>
                {description}
              </Text>
            ) : null}
          </div>
          {meta && meta.length > 0 ? (
            <ul className="mt-auto flex flex-wrap gap-1.5">
              {meta.map((token, index) => {
                const label = metaLabel(token);
                const icon = typeof token === "string" ? null : token.icon;
                const emphasis = typeof token !== "string" && token.emphasis;
                return (
                  <li
                    key={`${index}-${label}`}
                    className={cn(
                      "rounded-ax-inner inline-flex min-h-6 max-w-full min-w-0 items-center gap-1 border px-2 text-xs [&_svg]:size-3.5 [&_svg]:shrink-0",
                      emphasis
                        ? "bg-ax-accent-muted text-ax-text-accent border-transparent font-semibold"
                        : "border-ax-border text-ax-text-secondary"
                    )}
                  >
                    {icon}
                    <span className="truncate">{label}</span>
                  </li>
                );
              })}
            </ul>
          ) : null}
        </ClickableCard>
        {actions ? <div className="absolute end-2.5 top-2.5">{actions}</div> : null}
      </div>
    </li>
  );
}
