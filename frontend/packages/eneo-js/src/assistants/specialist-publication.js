/** @typedef {Pick<import("../types/resources").AssistantSparse, "id" | "name" | "published" | "completion_model_id" | "configured_specialist_ids">} SpaceAssistant */
/** @typedef {Pick<import("../types/schema").components["schemas"]["CompletionModelPublic"], "id" | "can_access" | "supports_tool_calling" | "security_classification">} SpaceModel */
/**
 * @typedef {object} SpecialistSpace
 * @property {string} name
 * @property {boolean} personal
 * @property {import("../types/resources").Space["security_classification"]} security_classification
 * @property {Pick<import("../types/resources").Assistant, "id" | "name" | "specialists"> | null} [default_assistant]
 * @property {SpaceModel[]} completion_models
 * @property {{ assistants: SpaceAssistant[] }} applications
 */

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
function consultsSpecialists(assistant, space) {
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
 * What the configured specialists' publication and models mean for ordinary chat.
 * Only the backend can evaluate all access and knowledge checks at ask time.
 * @param {readonly string[]} specialistIds
 * @param {SpecialistSpace} space
 * @param {boolean} consults
 */
export function specialistAvailability(specialistIds, space, consults) {
  if (!consults || space.personal || !specialistIds.length) return undefined;
  const byId = new Map(space.applications.assistants.map((assistant) => [assistant.id, assistant]));
  const known = specialistIds.flatMap((id) => byId.get(id) ?? []);
  if (!known.length) return undefined;
  const available = publishedSpecialistsWithModel(space);
  const noneAvailable = !known.some((item) => available.has(item.id));
  const drafts = known.filter((item) => !item.published);
  return noneAvailable || drafts.length > 0 ? { drafts, noneAvailable } : undefined;
}

/**
 * A space list's specialist_ids describes ordinary chat and omits drafts.
 * Never infer the saved configuration from it, even for an editor.
 * @param {string} assistantId
 * @param {SpecialistSpace} space
 */
export function publicationAvailability(assistantId, space) {
  const assistant = space.applications.assistants.find(({ id }) => id === assistantId);
  if (!assistant?.configured_specialist_ids?.length) return undefined;
  return specialistAvailability(
    assistant.configured_specialist_ids,
    space,
    consultsSpecialists(assistant, space)
  );
}

/**
 * Unpublishing preserves a link. Deleting the last link lets the assistant
 * answer on its own. Deleting the last usable specialist can leave only drafts.
 * @param {string} assistantId
 * @param {"delete" | "unpublish"} action
 * @param {SpecialistSpace} space
 * @param {string} locale
 * @param {(storedName: string) => string} [defaultName] Display name of the personal chat.
 */
export function removalImpact(assistantId, action, space, locale, defaultName) {
  const deleting = action === "delete";
  if (!deleting && space.personal) return undefined;
  const linked = space.applications.assistants.filter(
    (lead) => lead.id !== assistantId && lead.configured_specialist_ids?.includes(assistantId)
  );
  const names = [];
  const stranded = [];
  const available = publishedSpecialistsWithModel(space);
  const wasAvailable = available.delete(assistantId);
  for (const lead of linked) {
    const losesAccess =
      !space.personal && wasAvailable && lead.published && consultsSpecialists(lead, space);
    if (deleting || losesAccess) names.push(lead);
    if (!losesAccess) continue;
    const remaining = lead.configured_specialist_ids?.filter((id) => id !== assistantId) ?? [];
    if ((!deleting || remaining.length > 0) && !remaining.some((id) => available.has(id))) {
      stranded.push(lead);
    }
  }
  const personal = space.default_assistant;
  if (deleting && defaultName && personal?.specialists?.some(({ id }) => id === assistantId)) {
    names.push({ name: defaultName(personal.name) });
  }
  if (!names.length) return undefined;
  return { names: listNames(names, locale), stranded: listNames(stranded, locale) };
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
