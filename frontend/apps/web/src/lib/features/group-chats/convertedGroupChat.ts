import { EneoError, type Eneo } from "@eneo/eneo-js";

/**
 * Whether a group chat id that could not be found now names an assistant.
 *
 * A group chat converted to an assistant keeps its id, so a saved link to the
 * group chat can open that assistant instead. Only a missing group chat counts:
 * any other failure, such as refused access, is the group chat's own answer.
 */
export async function isConvertedGroupChat(
  eneo: Eneo,
  id: string,
  failure: unknown
): Promise<boolean> {
  if (!(failure instanceof EneoError) || failure.status !== 404) return false;
  return eneo.assistants.get({ id }).then(
    () => true,
    () => false
  );
}
