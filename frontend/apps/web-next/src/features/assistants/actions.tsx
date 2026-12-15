import type { DropdownMenuOption } from "@astryxdesign/core/DropdownMenu";
import { MoreMenu } from "@astryxdesign/core/MoreMenu";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowDownToLine, ArrowUpToLine, Pencil, Trash2 } from "lucide-react";
import { useLocale, useTranslations } from "use-intl";
import type { ReactNode, RefObject } from "react";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { createResourceActions } from "@/components/composites/resource-action-scope";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { useRemovalMutation } from "@/features/spaces/removal";
import { useSpace } from "@/features/spaces/use-space";
import type { ChatAppItem } from "./assistants";
import { specialistNotices, specialistSpace } from "./specialist-publication";
import { PublishDialog } from "./publish-dialog";
import { invalidateExpiringApiKeys } from "@/features/api-keys/api-keys";

function useSpaceInvalidation() {
  const { routeId } = useSpace();
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: ["spaces", routeId] });
}

/** Edit, publish/unpublish and delete, as far as the user may. */
function chatAppMenuItems(
  t: ReturnType<typeof useTranslations>,
  permissions: string[],
  {
    published,
    editHref,
    onPublish,
    onDelete
  }: {
    published: boolean;
    editHref: string;
    onPublish: () => void;
    onDelete: () => void;
  }
): DropdownMenuOption[] {
  return [
    ...(permissions.includes("edit")
      ? [{ label: t("edit"), icon: <Pencil aria-hidden="true" />, href: editHref }]
      : []),
    ...(permissions.includes("publish")
      ? [
          published
            ? {
                label: t("unpublish"),
                icon: <ArrowDownToLine aria-hidden="true" />,
                onClick: onPublish
              }
            : {
                label: t("publish"),
                icon: <ArrowUpToLine aria-hidden="true" />,
                onClick: onPublish
              }
        ]
      : []),
    ...(permissions.includes("delete")
      ? [
          {
            label: t("delete"),
            icon: <Trash2 aria-hidden="true" />,
            variant: "destructive" as const,
            onClick: onDelete
          }
        ]
      : [])
  ];
}

type ChatAppAction = "publish" | "delete";

const { ResourceActionScope, useOpenResourceAction } = createResourceActions<
  ChatAppItem,
  ChatAppAction
>();

function publishRequest(item: ChatAppItem): Promise<unknown> {
  return item.type === "group-chat"
    ? unwrap(
        browserApi.POST("/api/v1/group-chats/{id}/publish/", {
          params: { path: { id: item.id }, query: { published: !item.published } }
        })
      )
    : unwrap(
        browserApi.POST("/api/v1/assistants/{id}/publish/", {
          params: { path: { id: item.id }, query: { published: !item.published } }
        })
      );
}

function deleteRequest(item: ChatAppItem): Promise<unknown> {
  return item.type === "group-chat"
    ? unwrap(browserApi.DELETE("/api/v1/group-chats/{id}/", { params: { path: { id: item.id } } }))
    : unwrap(browserApi.DELETE("/api/v1/assistants/{id}/", { params: { path: { id: item.id } } }));
}

/** The publish and delete dialogs of an assistant's or group chat's menu, held above the rows and cards that open them. */
function ChatAppActionDialog({
  kind,
  resource: item,
  onClose
}: {
  kind: ChatAppAction;
  resource: ChatAppItem;
  onClose: () => void;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const { space } = useSpace();
  const invalidate = useSpaceInvalidation();
  const queryClient = useQueryClient();
  const isGroupChat = item.type === "group-chat";

  const publish = useMutation({
    mutationFn: () => publishRequest(item),
    onSuccess: () => {
      void invalidate();
      if (!isGroupChat) void invalidateExpiringApiKeys(queryClient);
      onClose();
    },
    onError: (error) => toastApiError(error, t)
  });

  const remove = useRemovalMutation({
    mutationFn: () => deleteRequest(item),
    refresh: invalidate,
    onRemoved: onClose
  });

  const onOpenChange = (open: boolean) => {
    if (!open) onClose();
  };

  const notices = isGroupChat
    ? undefined
    : specialistNotices(
        item,
        kind === "delete" ? "delete" : item.published ? "unpublish" : "publish",
        specialistSpace(space),
        t,
        locale
      );
  if (kind === "publish") {
    return (
      <PublishDialog
        open
        onOpenChange={onOpenChange}
        name={item.name}
        notices={notices}
        assistantId={isGroupChat ? undefined : item.id}
        published={item.published ?? false}
        pending={publish.isPending}
        publishHint={isGroupChat ? undefined : t("api_keys_notifications_publish_assistant_hint")}
        onConfirm={() => publish.mutate()}
      />
    );
  }
  return (
    <ConfirmDialogControlled
      open
      onOpenChange={onOpenChange}
      title={isGroupChat ? t("delete_group_chat") : t("delete_assistant")}
      description={
        isGroupChat
          ? t("confirm_delete_group_chat", { groupChatName: item.name })
          : t("confirm_delete_assistant", { name: item.name })
      }
      notices={notices}
      confirmLabel={remove.isPending ? t("deleting") : t("delete")}
      pending={remove.isPending}
      onConfirm={() => remove.mutate()}
    />
  );
}

/**
 * Above a collection of assistants and group chats: what their menus open. A
 * turn across 768 px replaces the rows with cards and the open dialog stays.
 * `focusTarget` is where focus goes when the control that opened one is gone.
 */
export function ChatAppActionScope({
  focusTarget,
  children
}: {
  focusTarget: RefObject<HTMLElement | null>;
  children: ReactNode;
}) {
  return (
    <ResourceActionScope Dialog={ChatAppActionDialog} focusTarget={focusTarget}>
      {children}
    </ResourceActionScope>
  );
}

/**
 * The menu of an assistant or group chat: edit, publish and delete, as far as
 * the user may. Moving an assistant to another space is not offered until the
 * move is reworked; `MoveResourceDialog` and the transfer endpoint remain.
 */
export function ChatAppActions({ item }: { item: ChatAppItem }) {
  const t = useTranslations();
  const { routeId } = useSpace();
  const open = useOpenResourceAction();
  const permissions = item.permissions ?? [];

  if (!permissions.some((permission) => ["edit", "publish", "delete"].includes(permission))) {
    return null;
  }

  const isGroupChat = item.type === "group-chat";
  return (
    <MoreMenu
      label={t("space_more_actions_for", { name: item.name })}
      alignment="end"
      items={chatAppMenuItems(t, permissions, {
        published: item.published ?? false,
        editHref: `/spaces/${routeId}/${isGroupChat ? "group-chats" : "assistants"}/${item.id}/edit`,
        onPublish: () => open("publish", item),
        onDelete: () => open("delete", item)
      })}
    />
  );
}
