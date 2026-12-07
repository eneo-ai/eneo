/** @typedef {Pick<import("../types/resources").AssistantSparse, "id" | "name" | "published" | "completion_model_id" | "specialist_ids">} SpaceAssistant */
/** @typedef {Pick<import("../types/schema").components["schemas"]["CompletionModelPublic"], "id" | "can_access" | "supports_tool_calling" | "security_classification">} SpaceModel */
/**
 * @typedef {object} SpecialistSpace
 * @property {string} name
 * @property {boolean} personal
 * @property {boolean} organization
 * @property {import("../types/resources").Space["security_classification"]} security_classification
 * @property {Pick<import("../types/resources").Assistant, "id" | "name" | "specialists"> | null} [default_assistant]
 * @property {SpaceModel[]} completion_models
 * @property {{ assistants: SpaceAssistant[] }} applications
 */

/**
 * Only shared spaces have viewers who are limited to published assistants.
 * @param {SpecialistSpace} space
 */
function hasViewers(space) {
  return !space.personal && !space.organization;
}

/**
 * @param {string} id
 * @param {SpecialistSpace} space
 */
export function isDraftSpecialist(id, space) {
  return (
    hasViewers(space) &&
    space.applications.assistants.find((item) => item.id === id)?.published === false
  );
}

/**
 * @param {SpaceModel} model
 * @param {SpecialistSpace} space
 */
function modelAvailableInSpace(model, space) {
  const required = space.security_classification;
  return (
    model.can_access &&
    (!required ||
      (model.security_classification != null &&
        model.security_classification.security_level >= required.security_level))
  );
}

/**
 * @param {SpaceAssistant} assistant
 * @param {SpecialistSpace} space
 */
export function consultsSpecialists(assistant, space) {
  return space.completion_models.some(
    (model) =>
      model.id === assistant.completion_model_id &&
      model.supports_tool_calling &&
      modelAvailableInSpace(model, space)
  );
}

/**
 * A specialist can answer using an accessible model in this space. Only the
 * orchestrating assistant needs a model that supports tool calling.
 * @param {SpecialistSpace} space
 */
function publishedSpecialistsWithModel(space) {
  const models = new Set(
    space.completion_models
      .filter((model) => modelAvailableInSpace(model, space))
      .map((model) => model.id)
  );
  return new Set(
    space.applications.assistants
      .filter(
        (item) => item.published && item.completion_model_id && models.has(item.completion_model_id)
      )
      .map((item) => item.id)
  );
}

/**
 * What the configured specialists' publication and models mean for viewers.
 * Only the backend can evaluate all access and knowledge checks at ask time.
 * @param {readonly string[]} specialistIds
 * @param {SpecialistSpace} space
 * @param {boolean} consults
 */
export function specialistAvailability(specialistIds, space, consults) {
  if (!consults || !hasViewers(space) || !specialistIds.length) return undefined;
  const byId = new Map(space.applications.assistants.map((assistant) => [assistant.id, assistant]));
  const known = specialistIds.flatMap((id) => byId.get(id) ?? []);
  if (!known.length) return undefined;
  const available = publishedSpecialistsWithModel(space);
  const noneAvailable = !known.some((item) => available.has(item.id));
  const drafts = known.filter((item) => !item.published);
  return noneAvailable || drafts.length > 0 ? { drafts, noneAvailable } : undefined;
}

/**
 * @param {string} assistantId
 * @param {SpecialistSpace} space
 */
function listedConsultersOf(assistantId, space) {
  return space.applications.assistants.filter(
    (item) => item.id !== assistantId && item.specialist_ids?.includes(assistantId)
  );
}

/**
 * Deletion and transfer also remove links on the separately listed default assistant.
 * @param {string} assistantId
 * @param {SpecialistSpace} space
 * @param {string} locale
 * @param {(storedName: string) => string} defaultName The name shown in this app's chat.
 */
export function listConsulterNames(assistantId, space, locale, defaultName) {
  const listed = listedConsultersOf(assistantId, space);
  const defaultAssistant = space.default_assistant;
  if (defaultAssistant?.specialists?.some(({ id }) => id === assistantId)) {
    return listNames([...listed, { name: defaultName(defaultAssistant.name) }], locale);
  }
  return listNames(listed, locale);
}

/**
 * @param {string} assistantId
 * @param {SpecialistSpace} space
 */
export function unpublishImpact(assistantId, space) {
  if (!hasViewers(space)) return undefined;
  const available = publishedSpecialistsWithModel(space);
  if (!available.delete(assistantId)) return undefined;
  const consulters = listedConsultersOf(assistantId, space).filter(
    (lead) => lead.published && consultsSpecialists(lead, space)
  );
  if (!consulters.length) return undefined;
  const stranded = consulters.filter(
    (lead) => !lead.specialist_ids?.some((id) => available.has(id))
  );
  return { consulters, stranded };
}

/**
 * @param {readonly {name: string}[]} assistants
 * @param {string} locale
 */
export function listNames(assistants, locale) {
  return new Intl.ListFormat(locale, { type: "conjunction" }).format(
    assistants.map((item) => item.name)
  );
}
