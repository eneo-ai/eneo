import { redirect } from "@sveltejs/kit";
import { resolve } from "$app/paths";
import { wordTemplates } from "$lib/features/mcp/documentTemplates";
import {
  canAttachSkills,
  emptySkillBindingCatalogPage,
  loadSkillBindingCatalogPage
} from "$lib/features/skills/skillBindingCatalog";

export const load = async (event) => {
  event.depends("space:skills");
  event.depends("organization:skills");
  const { eneo, currentSpace, user } = await event.parent();
  const supportsDirectSkills =
    !currentSpace.personal || currentSpace.default_assistant?.id !== event.params.assistantId;
  const canUseSkills = canAttachSkills(currentSpace, user);
  const [
    assistant,
    mcpServers,
    promptGuideAvailability,
    skills,
    skillConfiguration,
    documentTemplates,
    widgetStatus,
    models
  ] = await Promise.all([
    eneo.assistants.get({ id: event.params.assistantId }),
    eneo.assistants.listMCPServers({ id: event.params.assistantId }),
    // Prefetch so the toolbar's Prompt Guide button can render with the
    // correct enabled/disabled state on first paint — same cadence as the
    // History button next to it. Fail-closed: a thrown availability check
    // hides the button rather than risking a misleading enabled state.
    eneo.helpAssistants.runs
      .availability({ kind: "prompt_guide", target_id: event.params.assistantId })
      .catch(() => null),
    canUseSkills && supportsDirectSkills
      ? loadSkillBindingCatalogPage({
          eneo,
          spaceId: currentSpace.id,
          organizationSpace: currentSpace.organization === true
        })
      : Promise.resolve(emptySkillBindingCatalogPage()),
    canUseSkills && supportsDirectSkills
      ? eneo.skills.getAssistantConfiguration({
          spaceId: currentSpace.id,
          assistantId: event.params.assistantId
        })
      : Promise.resolve({ bindings: [], runtime: null }),
    // The organisation's document templates, for the file-creation capability's choice.
    eneo.documentTemplates.listAvailable().catch(() => ({ items: [] })),
    // Anyone who can read the assistant may ask, widget permission or not.
    eneo.assistants.getWidgetStatus({ id: event.params.assistantId }).catch(() => null),
    // Rerank models carry their security status for this space, so the
    // material settings can offer only the ones the space allows.
    eneo.models.list({ space: currentSpace })
  ]);

  // Help assistants are edited in the admin UI, not in a space. If someone
  // lands here via a stale link, send them to the help-assistants admin page.
  if ((assistant as { is_help_assistant?: boolean }).is_help_assistant) {
    redirect(307, resolve("/admin/help-assistants"));
  }

  return {
    assistant,
    mcpServers: mcpServers.items || [],
    promptGuideAvailability,
    skills,
    skillBindings: skillConfiguration.bindings,
    skillRuntime: skillConfiguration.runtime,
    supportsDirectSkills,
    canUseSkills,
    documentTemplates: wordTemplates(documentTemplates.items),
    // Visitors get the assistant as configured, tools included.
    widgetExposure: widgetStatus?.widget_exposure,
    exposedOnPublication: widgetStatus?.exposed_on_publication ?? false,
    servesActiveWidget: widgetStatus?.serves_active_widget ?? null,
    rerankModels: models.rerankModels ?? []
  };
};
