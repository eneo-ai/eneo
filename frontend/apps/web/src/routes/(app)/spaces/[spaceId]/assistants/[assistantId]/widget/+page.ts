import { error, redirect } from "@sveltejs/kit";
import { hasPermission } from "$lib/core/hasPermission.js";
import { m } from "$lib/paraglide/messages";
import type { PageLoad } from "./$types";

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
  if (!assistant) error(404, m.not_found());

  const isAdmin = hasPermission(user)("admin");
  // The policy is readable with the widgets permission, so every editor
  // checks limits against the same bounds the server enforces.
  const [widgets, policy, templates] = await Promise.all([
    eneo.widgets.list({ spaceId: currentSpace.id }),
    eneo.widgets.policy.get().catch(() => null),
    eneo.widgets.templates.list().catch(() => [])
  ]);

  return {
    ...event.data,
    assistant,
    widget: widgets.find((w) => w.target_id === assistantId && w.status !== "archived") ?? null,
    isAdmin,
    policy,
    templates
  };
};
