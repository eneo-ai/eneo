import { createFileRoute, notFound, redirect } from "@tanstack/react-router";
import { assistantQueryOptions } from "@/features/assistants/editor/use-assistant";
import { GroupChatEditor } from "@/features/group-chats/group-chat-editor";
import { groupChatQueryOptions } from "@/features/group-chats/use-group-chat";
import { browserApi } from "@/lib/api/browser";
import { orOn404 } from "@/lib/api/errors";
import { readFresh } from "@/lib/api/query";
import { spaceTitle } from "@/lib/route-head";

export const Route = createFileRoute("/_app/spaces/$spaceId/group-chats/$groupChatId/edit")({
  loader: {
    staleReloadMode: "blocking",
    handler: async ({ context, params }) => {
      const groupChat = await orOn404(
        readFresh(context.queryClient, groupChatQueryOptions(browserApi, params.groupChatId)),
        null
      );
      if (groupChat) return { name: groupChat.name };
      // A group chat converted to an assistant keeps its id, so a bookmark of
      // its editor opens the assistant's editor.
      const assistant = await orOn404(
        readFresh(context.queryClient, assistantQueryOptions(browserApi, params.groupChatId)),
        null
      );
      if (!assistant) throw notFound();
      throw redirect({
        to: "/spaces/$spaceId/assistants/$assistantId/edit",
        params: { spaceId: params.spaceId, assistantId: assistant.id },
        replace: true
      });
    }
  },
  head: ({ matches, match, loaderData }) =>
    spaceTitle(
      matches,
      match.context.t,
      loaderData
        ? match.context.t("space_edit_title", { name: loaderData.name })
        : match.context.t("assistants")
    ),
  remountDeps: ({ params }) => params.groupChatId,
  component: GroupChatEditPage
});

function GroupChatEditPage() {
  return <GroupChatEditor groupChatId={Route.useParams().groupChatId} />;
}
