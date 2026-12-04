import type { ChatAppItem } from "@/features/assistants/assistants";
import type { Space } from "./space";

/** Display name of a space model: its nickname, else the model name. */
export function modelDisplayName(model: { name: string; nickname?: string | null }): string {
  return model.nickname?.trim() || model.name;
}

/** The chat model an assistant uses, when the space still offers it. */
export function assistantModel(
  space: Space,
  item: ChatAppItem
): Space["completion_models"][number] | null {
  if (item.type === "group-chat" || !item.completion_model_id) return null;
  return (
    space.completion_models.find((candidate) => candidate.id === item.completion_model_id) ?? null
  );
}

/** Its display name. */
export function assistantModelName(space: Space, item: ChatAppItem): string | null {
  const model = assistantModel(space, item);
  return model ? modelDisplayName(model) : null;
}
