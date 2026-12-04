import { CornerDownRight, Network, TriangleAlert, Users } from "lucide-react";
import { useTranslations } from "use-intl";
import { ProviderLogo } from "@/components/ai-elements/provider-logo";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { iconUrl } from "@/components/composites/icon-field";
import { ResourceCard, type ResourceMeta } from "@/components/composites/resource-tile";
import { StatusLabel } from "@/components/composites/status-label";
import { assistantModel, modelDisplayName } from "@/features/spaces/space-models";
import { useSpace } from "@/features/spaces/use-space";
import { ChatAppActions } from "./actions";
import { chatPartnerHref, type ChatAppItem } from "./assistants";
import { SpecialistStack } from "./specialist-stack";
import { specialistRelations, type SpecialistRelations } from "./specialists";

type Translate = ReturnType<typeof useTranslations>;

/**
 * What an assistant is to the others in its space, in words: that it consults
 * specialists, and whose specialist it is. One assistant can be both. Its
 * editors also see when it has specialists it cannot consult.
 */
export function specialistRoleLabels(
  item: ChatAppItem,
  relations: SpecialistRelations,
  t: Translate
): { consults: string | null; consultedBy: string | null } {
  if (item.type !== "assistant") return { consults: null, consultedBy: null };
  const specialists = relations.consults(item.id);
  const leads = relations.consultedBy(item.id);
  return {
    consults:
      specialists.length > 0
        ? t("assistant_consults_specialists", { count: specialists.length })
        : relations.answersAlone(item.id) && item.permissions?.includes("edit")
          ? t("assistant_specialists_not_consulted")
          : null,
    consultedBy:
      leads.length === 1
        ? t("assistant_specialist_of", { name: leads[0]!.name })
        : leads.length > 1
          ? t("assistant_specialist_of_several", { count: leads.length })
          : null
  };
}

/**
 * Card for an assistant or group chat; the card opens the chat. The tile is
 * the uploaded icon or coloured initials (group chats show a people glyph),
 * the tokens name the chat model, with its provider's logo, when the space
 * still offers it. An assistant
 * that consults specialists says so first and shows their tiles, which open
 * the list of them; a specialist names the assistant that consults it.
 */
export function ChatAppTile({
  item,
  showStatus,
  showActions = true
}: {
  item: ChatAppItem;
  showStatus: boolean;
  /** The overview shows cards without the actions menu. */
  showActions?: boolean;
}) {
  const t = useTranslations();
  const { space, routeId } = useSpace();
  const model = assistantModel(space, item);
  const description = item.type === "group-chat" ? null : item.description;
  const relations = specialistRelations(space);
  const role = specialistRoleLabels(item, relations, t);
  const specialists = relations.consults(item.id);
  const meta: ResourceMeta[] = [
    ...(item.type === "group-chat" ? [t("space_group_chat")] : []),
    ...(role.consults
      ? [
          {
            label: role.consults,
            icon:
              specialists.length > 0 ? (
                <Network aria-hidden="true" />
              ) : (
                <TriangleAlert aria-hidden="true" />
              ),
            emphasis: specialists.length > 0
          }
        ]
      : []),
    ...(role.consultedBy
      ? [{ label: role.consultedBy, icon: <CornerDownRight aria-hidden="true" /> }]
      : []),
    ...(model
      ? [
          {
            label: modelDisplayName(model),
            // The provider's logo where there is one; an unknown provider shows the name alone.
            icon: (
              <ProviderLogo
                provider={model.org ?? model.provider_type}
                fallback={false}
                className="size-3.5"
              />
            )
          }
        ]
      : [])
  ];

  return (
    <ResourceCard
      href={chatPartnerHref(routeId, item)}
      name={item.name}
      tile={
        <EntityAvatar
          name={item.name}
          id={item.id}
          src={iconUrl(item.icon_id)}
          icon={item.type === "group-chat" ? <Users aria-hidden="true" /> : undefined}
          size="lg"
          className="size-9 [&_svg]:size-4.5"
        />
      }
      aside={
        specialists.length > 0 ? (
          // Beside a status label there is room for two tiles on the narrowest card.
          <SpecialistStack
            owner={item.name}
            specialists={specialists.map((specialist) => ({
              ...specialist,
              href: chatPartnerHref(routeId, specialist)
            }))}
            slots={showStatus ? 2 : 6}
          />
        ) : null
      }
      status={
        showStatus ? (
          <StatusLabel
            status={item.published ? "success" : "neutral"}
            label={item.published ? t("published") : t("draft")}
            className="text-xs font-semibold"
          />
        ) : null
      }
      description={description}
      meta={meta}
      actions={showActions ? <ChatAppActions item={item} /> : null}
    />
  );
}
