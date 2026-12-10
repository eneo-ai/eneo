import { Badge } from "@astryxdesign/core/Badge";
import {
  DropdownMenu,
  DropdownMenuDivider,
  DropdownMenuItem
} from "@astryxdesign/core/DropdownMenu";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { pixel, proportional, type TableColumn } from "@astryxdesign/core/Table";
import { VisuallyHidden } from "@astryxdesign/core/VisuallyHidden";
import { useQueryClient } from "@tanstack/react-query";
import { MoreHorizontal, Pencil, Trash2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useRef, useState } from "react";
import { Table } from "@/components/astryx/table";
import { ClientTime } from "@/components/composites/client-time";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { returnTarget } from "@/components/ui/dialog-focus";
import { useRemovalMutation } from "@/features/spaces/removal";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { useFocusRescue } from "@/lib/focus-rescue";
import { toast } from "@/lib/toast";
import {
  OPERATIONAL_MESSAGES_KEY,
  targetLabel,
  type DraftTarget,
  type OperationalMessage,
  type OperationalMessageStatus
} from "@/features/operational-messages/operational-messages";
import { MessageDialog, type MessageContext } from "./message-dialog";

const STATUS_BADGE: Record<OperationalMessageStatus, "info" | "success" | "neutral"> = {
  scheduled: "info",
  active: "success",
  ended: "neutral"
};

/** How much of a message names its row menu: enough to tell the rows apart. */
const MENU_NAME_LENGTH = 60;

function shortened(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > MENU_NAME_LENGTH ? `${flat.slice(0, MENU_NAME_LENGTH - 1)}…` : flat;
}

/** The row menu: edit, delete. */
function MessageActions({
  message,
  onEdit,
  onDelete
}: {
  message: OperationalMessage;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const t = useTranslations();
  const name = t("ui_more_actions_for", { name: shortened(message.message) });
  return (
    <DropdownMenu
      button={{
        label: name,
        tooltip: name,
        icon: <MoreHorizontal className="size-4" aria-hidden="true" />,
        isIconOnly: true,
        variant: "ghost",
        size: "sm"
      }}
      hasChevron={false}
      alignment="end"
    >
      <DropdownMenuItem icon={Pencil} label={t("edit")} onClick={onEdit} />
      <DropdownMenuDivider />
      <DropdownMenuItem
        icon={Trash2}
        label={t("delete")}
        variant="destructive"
        onClick={onDelete}
      />
    </DropdownMenu>
  );
}

/**
 * The messages, newest start first as the backend orders them, with a row
 * menu. Targeted messages add who sees them and, for administrators, who
 * posted them.
 */
export function MessageTable({
  messages,
  labelledBy,
  showTarget = false,
  showCreatedBy = false,
  onEdit,
  onDelete
}: {
  messages: OperationalMessage[];
  labelledBy: string;
  showTarget?: boolean;
  showCreatedBy?: boolean;
  onEdit: (message: OperationalMessage) => void;
  onDelete: (message: OperationalMessage) => void;
}) {
  const t = useTranslations();
  const severityLabel = (message: OperationalMessage) =>
    message.severity === "warning"
      ? t("operational_messages_severity_warning")
      : t("operational_messages_severity_info");
  const statusLabel: Record<OperationalMessageStatus, string> = {
    scheduled: t("operational_messages_status_scheduled"),
    active: t("operational_messages_status_active"),
    ended: t("operational_messages_status_ended")
  };

  const columns: TableColumn<OperationalMessage>[] = [
    {
      key: "message",
      header: t("operational_messages_col_message"),
      width: proportional(1, { minWidth: 240 }),
      renderCell: (message) => (
        <span className="line-clamp-3 break-words whitespace-pre-line">{message.message}</span>
      )
    },
    ...(showTarget
      ? [
          {
            key: "target",
            header: t("operational_messages_col_target"),
            width: pixel(200),
            renderCell: (message: OperationalMessage) => (
              <span className="break-words">{targetLabel(t, message)}</span>
            )
          }
        ]
      : []),
    ...(showCreatedBy
      ? [
          {
            key: "created_by",
            header: t("operational_messages_col_created_by"),
            width: pixel(200),
            renderCell: (message: OperationalMessage) => (
              <span className="break-all">{message.created_by ?? "–"}</span>
            )
          }
        ]
      : []),
    {
      key: "severity",
      header: t("operational_messages_col_severity"),
      width: pixel(110),
      renderCell: (message) => (
        <Badge
          variant={message.severity === "warning" ? "warning" : "info"}
          label={severityLabel(message)}
        />
      )
    },
    {
      key: "starts_at",
      header: t("operational_messages_col_start"),
      width: pixel(176),
      renderCell: (message) => <ClientTime value={message.starts_at} format="date_time" />
    },
    {
      key: "ends_at",
      header: t("operational_messages_col_end"),
      width: pixel(176),
      renderCell: (message) =>
        message.ends_at ? (
          <ClientTime value={message.ends_at} format="date_time" />
        ) : (
          <span className="text-ax-text-secondary">{t("operational_messages_no_end")}</span>
        )
    },
    {
      key: "status",
      header: t("operational_messages_col_status"),
      width: pixel(130),
      renderCell: (message) => (
        <Badge variant={STATUS_BADGE[message.status]} label={statusLabel[message.status]} />
      )
    },
    {
      key: "actions",
      header: <VisuallyHidden>{t("actions")}</VisuallyHidden>,
      width: pixel(64),
      align: "end",
      renderCell: (message) => (
        <MessageActions
          message={message}
          onEdit={() => onEdit(message)}
          onDelete={() => onDelete(message)}
        />
      )
    }
  ];

  return (
    <div className="border-ax-border bg-ax-card rounded-ax-container [&_thead_tr]:bg-ax-sunken overflow-hidden border">
      {/* Below its min width the table scrolls inside its own named region. */}
      <Table
        data={messages}
        columns={columns}
        idKey="id"
        hasHover
        aria-labelledby={labelledBy}
        pinnedColumn="message"
        pinnedEndColumn="actions"
      />
    </div>
  );
}

/** What is open: the create/edit dialog or a delete confirmation. */
type Flow =
  | { kind: "create"; target: DraftTarget }
  | { kind: "edit"; id: string }
  | { kind: "delete"; id: string }
  | null;

function deleteMessage(context: MessageContext, message: OperationalMessage) {
  return context.kind === "space"
    ? unwrap(
        browserApi.DELETE("/api/v1/spaces/{space_id}/operational-messages/{id}/", {
          params: { path: { space_id: context.spaceId, id: message.id } }
        })
      )
    : unwrap(
        browserApi.DELETE("/api/v1/admin/operational-messages/{id}/", {
          params: { path: { id: message.id } }
        })
      );
}

/**
 * Create, edit and delete for a list of messages: `create`, `edit` and
 * `remove` open the dialog or the confirmation, and `dialogs` renders them.
 * Focus goes back to the control that opened them, or to `fallbackFocus`.
 */
export function useMessageFlow({
  messages,
  context,
  fallbackFocus
}: {
  messages: OperationalMessage[] | undefined;
  context: MessageContext;
  fallbackFocus: React.RefObject<HTMLElement | null>;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const announce = useAnnounce();
  const [flow, setFlow] = useState<Flow>(null);
  // The control that started the flow (a create button or a row's menu
  // button): where focus goes back when the dialog closes.
  const opener = useRef<HTMLElement | null>(null);
  const rescue = useFocusRescue();

  const flowMessage =
    flow && "id" in flow ? (messages?.find((message) => message.id === flow.id) ?? null) : null;

  function start(next: Flow) {
    opener.current = returnTarget();
    setFlow(next);
  }

  function end() {
    setFlow(null);
    rescue(opener.current?.isConnected ? opener.current : fallbackFocus.current);
    opener.current = null;
  }

  const remove = useRemovalMutation({
    mutationFn: (message: OperationalMessage) => deleteMessage(context, message),
    // The lists and every banner: a deleted message stops showing at once.
    refresh: () => queryClient.invalidateQueries({ queryKey: OPERATIONAL_MESSAGES_KEY }),
    onRemoved: () => {
      setFlow(null);
      const text = t("operational_messages_deleted");
      announce(text);
      toast.success(text);
    },
    focusTarget: fallbackFocus
  });

  const dialogs = (
    <>
      <MessageDialog
        message={flow?.kind === "edit" ? flowMessage : null}
        context={context}
        defaultTarget={flow?.kind === "create" ? flow.target : { scopeType: "organisation" }}
        open={flow?.kind === "create" || (flow?.kind === "edit" && flowMessage !== null)}
        onOpenChange={(open) => {
          if (!open) end();
        }}
      />
      <ConfirmDialogControlled
        open={flow?.kind === "delete" && flowMessage !== null}
        onOpenChange={(open) => {
          if (!open) end();
        }}
        title={t("operational_messages_delete_title")}
        description={t("operational_messages_delete_desc")}
        confirmLabel={remove.isPending ? t("deleting") : t("delete")}
        pending={remove.isPending}
        onConfirm={() => {
          if (flowMessage) remove.mutate(flowMessage);
        }}
      />
    </>
  );

  return {
    create: (target: DraftTarget) => start({ kind: "create", target }),
    edit: (message: OperationalMessage) => start({ kind: "edit", id: message.id }),
    remove: (message: OperationalMessage) => start({ kind: "delete", id: message.id }),
    dialogs
  };
}
