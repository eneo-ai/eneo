import { m } from "$lib/paraglide/messages";
import { getLocale } from "$lib/paraglide/runtime";
import {
  consultersOf,
  consultsSpecialists,
  draftSpecialists,
  listNames,
  unpublishImpact,
  type SpecialistSpace
} from "./specialistPublication";

type Named = { id: string; name: string };

/**
 * What viewers lose when `assistant` changes publication: its draft specialists
 * when it is published, or its orchestrators' expertise when it is unpublished.
 * The space list is the source because it is refreshed after every save.
 */
export function publicationNotices(
  assistant: Named & { published: boolean },
  space: SpecialistSpace
): string[] {
  const locale = getLocale();
  if (!assistant.published) {
    const listed = space.applications.assistants.find(({ id }) => id === assistant.id);
    if (!listed) return [];
    const drafts = draftSpecialists(
      listed.specialist_ids ?? [],
      space,
      consultsSpecialists(listed, space)
    );
    if (!drafts) return [];
    return [
      drafts.nonePublished
        ? m.specialists_none_published_notice({ name: assistant.name })
        : m.specialists_drafts_notice({ names: listNames(drafts.drafts, locale) })
    ];
  }
  const impact = unpublishImpact(assistant.id, space);
  if (!impact) return [];
  return [
    m.specialist_unpublish_consulters({
      name: assistant.name,
      names: listNames(impact.consulters, locale)
    }),
    ...(impact.stranded.length > 0
      ? [m.specialist_unpublish_stranded({ names: listNames(impact.stranded, locale) })]
      : [])
  ];
}

/** Deleting an assistant also removes it from every assistant that consults it. */
export function deletionNotices(assistant: Named, space: SpecialistSpace): string[] {
  const consulters = consultersOf(assistant.id, space);
  return consulters.length > 0
    ? [m.assistant_delete_consulters({ names: listNames(consulters, getLocale()) })]
    : [];
}

/** Moving an assistant to another space drops its specialist links in both directions. */
export function moveNotices(assistant: Named, space: SpecialistSpace): string[] {
  const consulters = consultersOf(assistant.id, space);
  const listed = space.applications.assistants.find(({ id }) => id === assistant.id);
  return [
    ...(consulters.length > 0
      ? [m.assistant_move_consulters({ names: listNames(consulters, getLocale()) })]
      : []),
    ...((listed?.specialist_ids ?? []).length > 0 ? [m.assistant_move_own_specialists()] : [])
  ];
}
