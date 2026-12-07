import { redirect } from "@sveltejs/kit";
import { resolve } from "$app/paths";
import { isConvertedGroupChat } from "$lib/features/group-chats/convertedGroupChat";
import type { PageLoad } from "./$types";

export const load: PageLoad = async (event) => {
  const { eneo } = await event.parent();
  const { spaceId, groupChatId } = event.params;
  try {
    const groupChat = await eneo.groupChats.get({ id: groupChatId });
    return { groupChat };
  } catch (failure) {
    if (await isConvertedGroupChat(eneo, groupChatId, failure)) {
      redirect(
        307,
        resolve("/(app)/spaces/[spaceId]/assistants/[assistantId]/edit", {
          spaceId,
          assistantId: groupChatId
        })
      );
    }
    throw failure;
  }
};
