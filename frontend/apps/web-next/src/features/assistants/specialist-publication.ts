import {
  publicationAvailability,
  removalImpact,
  listNames,
  specialistAvailability,
  type SpecialistSpace
} from "@eneo/eneo-js/assistants/specialist-publication";
import type { Space } from "@/features/spaces/space";
import { displayPartnerName } from "@/lib/chat/partner-name";

type Translate = (key: string, values?: Record<string, string>) => string;
type Named = { id: string; name: string };

export function specialistSpace(space: Space): SpecialistSpace {
  return {
    name: space.name,
    personal: space.personal,
    security_classification: space.security_classification,
    default_assistant: space.default_assistant,
    completion_models: space.completion_models,
    applications: { assistants: space.applications?.assistants.items ?? [] }
  };
}

export function availabilityNotice(
  impact: ReturnType<typeof specialistAvailability>,
  assistantName: string,
  t: Translate,
  locale: string
): string | undefined {
  if (!impact) return undefined;
  return impact.noneAvailable
    ? t("specialists_none_available_notice", { name: assistantName })
    : t("specialists_drafts_named", { names: listNames(impact.drafts, locale) });
}

export function specialistNotices(
  assistant: Named,
  action: "publish" | "unpublish" | "delete",
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  if (action === "publish") {
    const notice = availabilityNotice(
      publicationAvailability(assistant.id, space),
      assistant.name,
      t,
      locale
    );
    return notice ? [notice] : [];
  }
  const impact = removalImpact(assistant.id, action, space, locale, (name) =>
    displayPartnerName(
      { type: "default-assistant", name, personalSpace: space.personal, spaceName: space.name },
      t
    )
  );
  if (!impact) return [];
  const { names, stranded } = impact;
  return [
    action === "delete"
      ? t("assistant_delete_consulters", { names })
      : t("specialist_unpublish_consulters", { name: assistant.name, names }),
    ...(stranded ? [t("specialist_removal_blocks_chat", { names: stranded })] : [])
  ];
}
