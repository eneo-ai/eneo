import type { Schema } from "@/lib/api/models";

type SpaceAssistant = Pick<
  Schema<"AssistantSparse">,
  "id" | "name" | "published" | "completion_model_id" | "specialist_ids"
>;

export type SpecialistSpace = {
  personal: boolean;
  organization: boolean;
  completion_models: { id: string; supports_tool_calling?: boolean }[];
  applications?: { assistants: { items: SpaceAssistant[] } } | null;
};

type Translate = (key: string, values?: Record<string, string>) => string;
type Named = { id: string; name: string };

function assistantsOf(space: SpecialistSpace): SpaceAssistant[] {
  return space.applications?.assistants.items ?? [];
}

/**
 * Only a shared space has viewers, the one role that cannot use a draft: a
 * personal space has no publishing and the organization space admits admins
 * only. Elsewhere a specialist's publication changes nothing.
 */
export function publicationAffectsSpecialists(space: SpecialistSpace): boolean {
  return !space.personal && !space.organization;
}

/** An assistant consults its specialists only when its model can call tools. */
export function consultsSpecialists(
  assistant: Pick<SpaceAssistant, "completion_model_id">,
  space: SpecialistSpace
): boolean {
  if (!assistant.completion_model_id) return false;
  const model = space.completion_models.find(({ id }) => id === assistant.completion_model_id);
  return model?.supports_tool_calling === true;
}

export function isDraftSpecialist(specialistId: string, space: SpecialistSpace): boolean {
  if (!publicationAffectsSpecialists(space)) return false;
  return assistantsOf(space).find(({ id }) => id === specialistId)?.published === false;
}

export type DraftSpecialists = {
  drafts: SpaceAssistant[];
  /** No specialist is published: a viewer's question is refused outright. */
  nonePublished: boolean;
};

/**
 * The drafts among an orchestrator's specialists, as they affect viewers.
 * Undefined when viewers lose nothing: no viewers can exist, the assistant
 * does not consult specialists, or every specialist is published.
 */
export function draftSpecialists(
  specialistIds: readonly string[],
  space: SpecialistSpace,
  consults: boolean
): DraftSpecialists | undefined {
  if (!consults || !publicationAffectsSpecialists(space)) return undefined;
  const byId = new Map(assistantsOf(space).map((assistant) => [assistant.id, assistant]));
  const known = specialistIds.flatMap((id) => byId.get(id) ?? []);
  const drafts = known.filter(({ published }) => !published);
  if (drafts.length === 0) return undefined;
  return { drafts, nonePublished: drafts.length === known.length };
}

/** Every assistant in the space that has `assistantId` as a specialist. */
export function consultersOf(assistantId: string, space: SpecialistSpace): SpaceAssistant[] {
  return assistantsOf(space).filter(
    ({ id, specialist_ids }) => id !== assistantId && (specialist_ids ?? []).includes(assistantId)
  );
}

export function listNames(assistants: readonly { name: string }[], locale: string): string {
  return new Intl.ListFormat(locale, { type: "conjunction" }).format(
    assistants.map(({ name }) => name)
  );
}

/** The notice under an orchestrator's specialists, or undefined when viewers miss nothing. */
export function draftsNotice(
  drafts: DraftSpecialists | undefined,
  assistantName: string,
  t: Translate,
  locale: string
): string | undefined {
  if (!drafts) return undefined;
  return drafts.nonePublished
    ? t("specialists_none_published_notice", { name: assistantName })
    : t("specialists_drafts_notice", { names: listNames(drafts.drafts, locale) });
}

/**
 * What viewers lose when `assistant` changes publication: its draft specialists
 * when it is published, or its orchestrators' expertise when it is unpublished.
 * The space list is the source because it is refreshed after every save.
 */
export function publicationNotices(
  assistant: Named & { published: boolean },
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  if (!publicationAffectsSpecialists(space)) return [];
  const listed = assistantsOf(space).find(({ id }) => id === assistant.id);
  if (!assistant.published) {
    if (!listed) return [];
    const drafts = draftSpecialists(
      listed.specialist_ids ?? [],
      space,
      consultsSpecialists(listed, space)
    );
    const notice = draftsNotice(drafts, assistant.name, t, locale);
    return notice ? [notice] : [];
  }
  const published = new Set(
    assistantsOf(space)
      .filter((item) => item.published)
      .map(({ id }) => id)
  );
  const consulters = consultersOf(assistant.id, space).filter(
    (consulter) => consulter.published && consultsSpecialists(consulter, space)
  );
  if (consulters.length === 0) return [];
  const stranded = consulters.filter(({ specialist_ids }) =>
    (specialist_ids ?? []).every((id) => id === assistant.id || !published.has(id))
  );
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

/** Deleting an assistant also removes it from every assistant that consults it. */
export function deletionNotices(
  assistant: Named,
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  const consulters = consultersOf(assistant.id, space);
  return consulters.length > 0
    ? [t("assistant_delete_consulters", { names: listNames(consulters, locale) })]
    : [];
}

/** Moving an assistant to another space drops its specialist links in both directions. */
export function moveNotices(
  assistant: Named,
  space: SpecialistSpace,
  t: Translate,
  locale: string
): string[] {
  const consulters = consultersOf(assistant.id, space);
  const listed = assistantsOf(space).find(({ id }) => id === assistant.id);
  return [
    ...(consulters.length > 0
      ? [t("assistant_move_consulters", { names: listNames(consulters, locale) })]
      : []),
    ...((listed?.specialist_ids ?? []).length > 0 ? [t("assistant_move_own_specialists")] : [])
  ];
}
