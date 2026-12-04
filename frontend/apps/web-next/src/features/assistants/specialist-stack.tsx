import { EntityAvatar } from "@/components/composites/entity-avatar";
import { iconUrl } from "@/components/composites/icon-field";
import type { AssistantSparse } from "./assistants";

/**
 * The specialists an assistant consults as overlapping tiles, each in its own
 * colour, then "+n" for the ones that do not fit. A picture only: the card's
 * token beside it says how many there are, so this is hidden from assistive
 * technology.
 */
export function SpecialistStack({
  specialists,
  slots
}: {
  specialists: Pick<AssistantSparse, "id" | "name" | "icon_id">[];
  /** How many tiles fit, the "+n" tile included. */
  slots: number;
}) {
  if (specialists.length === 0) return null;
  const shown =
    specialists.length > slots ? specialists.slice(0, Math.max(slots - 1, 1)) : specialists;
  const hidden = specialists.length - shown.length;

  return (
    <span aria-hidden="true" className="flex shrink-0 items-center ps-2">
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
        <span className="border-ax-card bg-ax-muted text-ax-text-secondary rounded-ax-inner -ms-2 box-content inline-flex h-6 min-w-6 items-center justify-center border-2 px-0.5 text-[0.625rem] leading-none font-semibold tabular-nums">
          +{hidden}
        </span>
      ) : null}
    </span>
  );
}
