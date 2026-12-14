import { m } from "$lib/paraglide/messages";
import { getLocale } from "$lib/paraglide/runtime";
import {
  listNames,
  publicationAvailability,
  removalImpact,
  type SpecialistSpace,
  type specialistAvailability
} from "@eneo/eneo-js/assistants/specialist-publication";

export function availabilityNotice(
  impact: ReturnType<typeof specialistAvailability>,
  name: string,
  preview = false
): string | undefined {
  if (!impact) return undefined;
  if (impact.noneAvailable) {
    return preview
      ? m.specialists_none_available_after_save({ name })
      : m.specialists_none_available_notice({ name });
  }
  const names = listNames(impact.drafts, getLocale());
  return preview
    ? m.specialists_drafts_after_save({ names })
    : m.specialists_drafts_named({ names });
}

export function specialistNotices(
  assistant: { id: string; name: string },
  action: "publish" | "unpublish" | "delete",
  space: SpecialistSpace
): string[] {
  if (action === "publish") {
    const notice = availabilityNotice(publicationAvailability(assistant.id, space), assistant.name);
    return notice ? [notice] : [];
  }
  const impact = removalImpact(assistant.id, action, space, getLocale(), () =>
    m.personal_assistant()
  );
  if (!impact) return [];
  const { names, stranded } = impact;
  return [
    action === "delete"
      ? m.assistant_delete_consulters({ names })
      : m.specialist_unpublish_consulters({ name: assistant.name, names }),
    ...(stranded ? [m.specialist_removal_blocks_chat({ names: stranded })] : [])
  ];
}
