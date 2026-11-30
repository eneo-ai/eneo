import type { AssistantSparse } from "@eneo/eneo-js";

export type SpaceAssistant = Pick<
  AssistantSparse,
  "id" | "name" | "published" | "completion_model_id" | "specialist_ids"
>;

export type SpecialistSpace = {
  personal: boolean;
  organization: boolean;
  completion_models: { id: string; supports_tool_calling?: boolean }[];
  applications: { assistants: SpaceAssistant[] };
};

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
  return space.applications.assistants.find(({ id }) => id === specialistId)?.published === false;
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
  const byId = new Map(space.applications.assistants.map((assistant) => [assistant.id, assistant]));
  const known = specialistIds.flatMap((id) => byId.get(id) ?? []);
  const drafts = known.filter(({ published }) => !published);
  if (drafts.length === 0) return undefined;
  return { drafts, nonePublished: drafts.length === known.length };
}

/** Every assistant in the space that has `assistantId` as a specialist. */
export function consultersOf(assistantId: string, space: SpecialistSpace): SpaceAssistant[] {
  return space.applications.assistants.filter(
    ({ id, specialist_ids }) => id !== assistantId && (specialist_ids ?? []).includes(assistantId)
  );
}

export type UnpublishImpact = {
  /** Published orchestrators that stop consulting the assistant for viewers. */
  consulters: SpaceAssistant[];
  /** Those of them left without any published specialist. */
  stranded: SpaceAssistant[];
};

/** What viewers lose when `assistantId` is unpublished, if anything. */
export function unpublishImpact(
  assistantId: string,
  space: SpecialistSpace
): UnpublishImpact | undefined {
  if (!publicationAffectsSpecialists(space)) return undefined;
  const published = new Set(
    space.applications.assistants.filter((assistant) => assistant.published).map(({ id }) => id)
  );
  const consulters = consultersOf(assistantId, space).filter(
    (consulter) => consulter.published && consultsSpecialists(consulter, space)
  );
  if (consulters.length === 0) return undefined;
  const stranded = consulters.filter(({ specialist_ids }) =>
    (specialist_ids ?? []).every((id) => id === assistantId || !published.has(id))
  );
  return { consulters, stranded };
}

export function listNames(assistants: readonly { name: string }[], locale: string): string {
  return new Intl.ListFormat(locale, { type: "conjunction" }).format(
    assistants.map(({ name }) => name)
  );
}
