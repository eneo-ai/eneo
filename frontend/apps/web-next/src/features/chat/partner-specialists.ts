import { chatPartnerHref } from "@/features/assistants/assistants";
import type { Space, SpaceRouteId } from "@/features/spaces/space";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner } from "@/lib/chat/types";

const swedishCompare = new Intl.Collator("sv").compare;

/**
 * The specialists a chat's start view names, each with the icon the space lists
 * for it and a link to its own chat. A Help Assistant is left out: it is never
 * consulted and has no chat of its own. `listedOnly` keeps the specialists the
 * space lists for this reader, for links the server has not filtered.
 */
export function partnerSpecialists(
  specialists: Schema<"AssistantSpecialistPublic">[],
  space: Space,
  routeId: SpaceRouteId,
  { listedOnly = false }: { listedOnly?: boolean } = {}
): NonNullable<ChatPartner["specialists"]> {
  const icons = new Map(
    (space.applications?.assistants.items ?? []).map((item) => [item.id, item.icon_id ?? null])
  );
  return specialists
    .filter((specialist) => !specialist.is_help_assistant)
    .filter((specialist) => !listedOnly || icons.has(specialist.id))
    .map((specialist) => ({
      id: specialist.id,
      name: specialist.handle,
      iconId: icons.get(specialist.id) ?? null,
      href: chatPartnerHref(routeId, { type: "assistant", id: specialist.id })
    }))
    .sort((a, b) => swedishCompare(a.name, b.name));
}
