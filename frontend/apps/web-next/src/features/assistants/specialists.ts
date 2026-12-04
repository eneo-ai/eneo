import type { Space } from "@/features/spaces/space";
import type { AssistantSparse } from "./assistants";

/** Who consults whom among the assistants a reader is given for a space. */
export type SpecialistRelations = {
  /** The specialists an assistant consults before it answers, by name. */
  consults: (assistantId: string) => AssistantSparse[];
  /** The assistants that consult this one, by name. */
  consultedBy: (assistantId: string) => AssistantSparse[];
  /** It has specialists, but its model cannot call tools, so it answers alone. */
  answersAlone: (assistantId: string) => boolean;
};

const swedishCompare = new Intl.Collator("sv").compare;
const NONE: AssistantSparse[] = [];
const cache = new WeakMap<Space, SpecialistRelations>();

/**
 * The relations of one space object, worked out once however many cards ask.
 *
 * Being a specialist is a relation, not a kind of assistant: one assistant can
 * be consulted by several and consult others itself. An assistant consults
 * only with a model the space offers that can call tools (the backend's
 * `Assistant.orchestrates`), and only such an assistant makes another one its
 * specialist here.
 */
export function specialistRelations(space: Space): SpecialistRelations {
  const known = cache.get(space);
  if (known) return known;

  const assistants = space.applications?.assistants.items ?? [];
  const byId = new Map(assistants.map((assistant) => [assistant.id, assistant]));
  const toolModels = new Set(
    space.completion_models
      .filter((model) => model.supports_tool_calling === true)
      .map((model) => model.id)
  );
  const consults = new Map<string, AssistantSparse[]>();
  const consultedBy = new Map<string, AssistantSparse[]>();
  const alone = new Set<string>();
  const byName = (a: AssistantSparse, b: AssistantSparse) => swedishCompare(a.name, b.name);

  for (const assistant of assistants) {
    const specialists = (assistant.specialist_ids ?? [])
      .map((id) => byId.get(id))
      .filter((specialist): specialist is AssistantSparse => specialist !== undefined);
    if (specialists.length === 0) continue;
    if (!assistant.completion_model_id || !toolModels.has(assistant.completion_model_id)) {
      alone.add(assistant.id);
      continue;
    }
    consults.set(assistant.id, specialists.sort(byName));
    for (const specialist of specialists) {
      const leads = consultedBy.get(specialist.id) ?? [];
      leads.push(assistant);
      consultedBy.set(specialist.id, leads);
    }
  }
  for (const leads of consultedBy.values()) leads.sort(byName);

  const relations: SpecialistRelations = {
    consults: (id) => consults.get(id) ?? NONE,
    consultedBy: (id) => consultedBy.get(id) ?? NONE,
    answersAlone: (id) => alone.has(id)
  };
  cache.set(space, relations);
  return relations;
}
