import { EneoError, type Eneo } from "@eneo/eneo-js";
import { error, redirect } from "@sveltejs/kit";
import { hasPermission } from "$lib/core/hasPermission.js";
import type { PageLoad } from "./$types";

async function selectedWidget(eneo: Eneo, id: string) {
  if (!/^[a-z0-9-]+$/i.test(id)) return [];
  try {
    return [await eneo.widgets.get({ id })];
  } catch (cause) {
    if (cause instanceof EneoError && (cause.status === 404 || cause.status === 422)) return [];
    throw cause;
  }
}

export const load: PageLoad = async (event) => {
  const { eneo, user, currentSpace } = await event.parent();
  const { spaceId, assistantId } = event.params;

  // The widgets permission unlocks the feature; the backend enforces it too.
  if (!hasPermission(user)("widgets")) {
    redirect(302, `/spaces/${spaceId}/assistants/${assistantId}/edit`);
  }

  // The space already contains the assistants this reader can see. Opening
  // the widget only needs the target's identity, icon and publication state.
  const assistant =
    currentSpace.applications?.assistants.items.find(({ id }) => id === assistantId) ??
    (currentSpace.default_assistant?.id === assistantId
      ? await eneo.assistants.get({ id: assistantId })
      : null);
  if (!assistant) error(404);

  const isAdmin = hasPermission(user)("admin");
  // The policy is readable with the widgets permission, so every editor
  // checks limits against the same bounds the server enforces.
  const selected = event.url.searchParams.get("widget");
  const [widgets, policy, templates] = await Promise.all([
    selected !== null
      ? selectedWidget(eneo, selected)
      : eneo.widgets.list({ spaceId: currentSpace.id }),
    eneo.widgets.policy.get().catch(() => null),
    eneo.widgets.templates.list().catch(() => [])
  ]);

  const choices = widgets.filter(
    (widget) =>
      widget.space_id === currentSpace.id &&
      widget.target_id === assistantId &&
      widget.status !== "archived" &&
      (selected === null || selected === widget.id)
  );

  return {
    ...event.data,
    selectedWidgetId: selected,
    assistant,
    widget: choices.length === 1 ? choices[0] : null,
    choices: choices.length > 1 ? choices : [],
    isAdmin,
    policy,
    templates
  };
};
