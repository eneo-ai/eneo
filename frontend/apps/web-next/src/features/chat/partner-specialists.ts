import { chatPartnerHref } from "@/features/assistants/assistants";
import type { Space, SpaceRouteId } from "@/features/spaces/space";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner } from "@/lib/chat/types";

const swedishCompare = new Intl.Collator("sv").compare;

/**
 * An assistant's specialists as the start screen links them: by name, each
 * with its own icon (read from the space's list, the full assistant carries
 * none) and the address of its own chat. The backend has already left out the
 * specialists this reader may not use.
 */
export function partnerSpecialists(
  specialists: Schema<"AssistantSpecialistPublic">[],
  space: Space,
  routeId: SpaceRouteId
): NonNullable<ChatPartner["specialists"]> {
  const icons = new Map(
    (space.applications?.assistants.items ?? []).map((item) => [item.id, item.icon_id ?? null])
  );
  return specialists
    .map((specialist) => ({
      id: specialist.id,
      name: specialist.handle,
      iconId: icons.get(specialist.id) ?? null,
      href: chatPartnerHref(routeId, { type: "assistant", id: specialist.id })
    }))
    .sort((a, b) => swedishCompare(a.name, b.name));
}
