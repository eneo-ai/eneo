import { Button } from "@astryxdesign/core/Button";
import { VisuallyHidden } from "@astryxdesign/core/VisuallyHidden";
import { useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useMemo, useRef } from "react";
import { QueryStateBoundary } from "@/components/composites/query-state";
import { SettingsGroup } from "@/components/composites/settings-rows";
import type { MessageContext } from "@/features/admin/operational-messages/message-dialog";
import { MessageTable, useMessageFlow } from "@/features/admin/operational-messages/message-table";
import { spaceOperationalMessagesQueryOptions } from "@/features/operational-messages/operational-messages";
import { useSpace } from "@/features/spaces/use-space";
import { browserApi } from "@/lib/api/browser";

/**
 * A space's operational messages, for its administrators: shown to everyone
 * using the space or one of its assistants. Created, edited and deleted with
 * the same dialog as the administration page, through the space's endpoints.
 */
export function SpaceOperationalMessagesSection() {
  const t = useTranslations();
  const { space } = useSpace();
  const tableLabelId = useId();
  const createRef = useRef<HTMLButtonElement>(null);
  const list = useQuery(spaceOperationalMessagesQueryOptions(browserApi, space.id));
  const assistants = space.applications?.assistants.items;
  const context = useMemo<MessageContext>(
    () => ({
      kind: "space",
      spaceId: space.id,
      assistants: (assistants ?? []).map(({ id, name }) => ({ id, name }))
    }),
    [space.id, assistants]
  );
  const flow = useMessageFlow({ messages: list.data, context, fallbackFocus: createRef });

  return (
    <SettingsGroup
      title={t("operational_messages")}
      description={t("operational_messages_space_intro")}
      headerEnd={
        <Button
          ref={createRef}
          size="sm"
          label={t("operational_messages_create")}
          icon={<Plus aria-hidden="true" />}
          onClick={() => flow.create({ scopeType: "space", scopeId: space.id })}
        />
      }
    >
      <QueryStateBoundary query={list} rows={3}>
        {(messages) =>
          messages.length === 0 ? (
            <p className="text-ax-text-secondary text-sm">
              {t("operational_messages_empty_title")}
            </p>
          ) : (
            <>
              <VisuallyHidden id={tableLabelId}>{t("operational_messages")}</VisuallyHidden>
              <MessageTable
                messages={messages}
                labelledBy={tableLabelId}
                showTarget
                onEdit={flow.edit}
                onDelete={flow.remove}
              />
            </>
          )
        }
      </QueryStateBoundary>
      {flow.dialogs}
    </SettingsGroup>
  );
}
