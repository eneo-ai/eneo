import {
  listConsulterNames,
  consultsSpecialists,
  listNames,
  specialistAvailability,
  unpublishImpact,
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
    organization: space.organization,
    security_classification: space.security_classification,
    default_assistant: space.default_assistant,
    completion_models: space.completion_models,
    applications: { assistants: space.applications?.assistants.items ?? [] }
  };
}

/** The notice under an orchestrator's specialists, or undefined when viewers miss nothing. */
export function availabilityNotice(
  impact: ReturnType<typeof specialistAvailability>,
  assistantName: string,
  t: Translate,
  locale: string
): string | undefined {
  if (!impact) return undefined;
  return impact.noneAvailable
    ? t("specialists_none_available_notice", { name: assistantName })
    : t("specialists_drafts_notice", { names: listNames(impact.drafts, locale) });
}

/**
 * What viewers lose when `assistant` changes publication: its unavailable specialists
 * when it is published, or its orchestrators' expertise when it is unpublished.
 * The space list is the source because it is refreshed after every save.
 */
export function publicationNotices(
  assistant: Named & { published: boolean },
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  const listed = space.applications.assistants.find(({ id }) => id === assistant.id);
  if (!assistant.published) {
    if (!listed) return [];
    const impact = specialistAvailability(
      listed.specialist_ids ?? [],
      space,
      consultsSpecialists(listed, space)
    );
    const notice = availabilityNotice(impact, assistant.name, t, locale);
    return notice ? [notice] : [];
  }
  const impact = unpublishImpact(assistant.id, space);
  if (!impact) return [];
  const { consulters, stranded } = impact;
  return [
    t("specialist_unpublish_consulters", {
      name: assistant.name,
      names: listNames(consulters, locale)
    }),
    ...(stranded.length > 0
      ? [t("specialist_unpublish_stranded", { names: listNames(stranded, locale) })]
      : [])
  ];
}

function removalNames(assistant: Named, space: SpecialistSpace, t: Translate, locale: string) {
  return listConsulterNames(assistant.id, space, locale, (name) =>
    displayPartnerName(
      { type: "default-assistant", name, personalSpace: space.personal, spaceName: space.name },
      t
    )
  );
}

/** Deleting an assistant also removes it from every assistant that consults it. */
export function deletionNotices(
  assistant: Named,
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  const names = removalNames(assistant, space, t, locale);
  return names ? [t("assistant_delete_consulters", { names })] : [];
}

/** Moving an assistant to another space drops its specialist links in both directions. */
export function moveNotices(
  assistant: Named,
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  const names = removalNames(assistant, space, t, locale);
  const listed = space.applications.assistants.find(({ id }) => id === assistant.id);
  return [
    ...(names ? [t("assistant_move_consulters", { names })] : []),
    ...((listed?.specialist_ids ?? []).length > 0 ? [t("assistant_move_own_specialists")] : [])
  ];
}
