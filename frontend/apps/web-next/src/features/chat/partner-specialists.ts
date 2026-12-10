import { chatPartnerHref } from "@/features/assistants/assistants";
import type { Space, SpaceRouteId } from "@/features/spaces/space";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner } from "@/lib/chat/types";

const swedishCompare = new Intl.Collator("sv").compare;

/**
 * The specialists a chat's start view names, each with the icon the space lists
 * for it and a link to its own chat. A Help Assistant is left out: it is never
 * consulted and has no chat of its own. Chat uses the space's consumable links;
 * assistant settings retain the full editable configuration.
 */
export function partnerSpecialists(
  links: Schema<"AssistantSpecialistPublic">[],
  space: Space,
  routeId: SpaceRouteId,
  eligibleIds?: readonly string[]
): Required<Pick<ChatPartner, "specialists" | "hasConfiguredSpecialists">> {
  const listed = space.applications?.assistants.items ?? [];
  const eligible = new Set(
    eligibleIds ?? listed.filter((item) => space.personal || item.published).map((item) => item.id)
  );
  const icons = new Map(listed.map((item) => [item.id, item.icon_id ?? null]));
  const configured = links.filter((specialist) => !specialist.is_help_assistant);
  const specialists = configured
    .filter((specialist) => eligible.has(specialist.id))
    .map((specialist) => ({
      id: specialist.id,
      name: specialist.handle,
      iconId: icons.get(specialist.id) ?? null,
      href: chatPartnerHref(routeId, { type: "assistant", id: specialist.id })
    }))
    .sort((a, b) => swedishCompare(a.name, b.name));
  return { specialists, hasConfiguredSpecialists: configured.length > 0 };
}
