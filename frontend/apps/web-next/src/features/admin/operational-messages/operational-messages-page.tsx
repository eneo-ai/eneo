import { Button } from "@astryxdesign/core/Button";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { useQuery } from "@tanstack/react-query";
import { Building2, Megaphone, Plus, Target } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useRef, useState } from "react";
import { EmptyState } from "@/components/composites/empty-state";
import { PageHeader } from "@/components/composites/page-header";
import { QueryStateBoundary } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import {
  isOrganisationWide,
  operationalMessagesQueryOptions,
  type DraftTarget,
  type OperationalMessage
} from "@/features/operational-messages/operational-messages";
import type { MessageContext } from "./message-dialog";
import { MessageTable, useMessageFlow } from "./message-table";

type TabId = "organisation" | "targeted";

const ADMIN: MessageContext = { kind: "admin" };

/** Where a message created from each tab points at first. */
const NEW_TARGET: Record<TabId, DraftTarget> = {
  organisation: { scopeType: "organisation" },
  targeted: { scopeType: "model" }
};

const activeCount = (messages: OperationalMessage[]) =>
  messages.filter((message) => message.status === "active").length;

/**
 * Admin → Driftmeddelanden: one tab for the messages everyone in the
 * organisation sees, one for the targeted ones (a model, or a space or
 * assistant they were posted from). Each tab names how many of its messages
 * show now.
 */
export function OperationalMessagesPage() {
  const t = useTranslations();
  const ids = useId();
  const headingId = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const list = useQuery(operationalMessagesQueryOptions(browserApi));
  const [tab, setTab] = useState<TabId>("organisation");
  const flow = useMessageFlow({ messages: list.data, context: ADMIN, fallbackFocus: headingRef });

  const organisation = list.data?.filter(isOrganisationWide) ?? [];
  const targeted = list.data?.filter((message) => !isOrganisationWide(message)) ?? [];
  const shown = tab === "organisation" ? organisation : targeted;

  const tabId = (value: TabId) => `${ids}-tab-${value}`;
  const panelId = (value: TabId) => `${ids}-panel-${value}`;
  const tabLabel = (label: string, messages: OperationalMessage[]) =>
    list.data ? `${label} (${activeCount(messages)})` : label;

  const createButton = (
    <Button
      variant="primary"
      label={t("operational_messages_create")}
      icon={<Plus aria-hidden="true" />}
      onClick={() => flow.create(NEW_TARGET[tab])}
    />
  );

  return (
    <div className="flex w-full flex-col gap-6">
      <PageHeader
        title={t("operational_messages")}
        description={t("operational_messages_intro")}
        headingId={headingId}
        headingRef={headingRef}
        tour="operational-messages"
        // The empty state carries its own; a failed or loading list still allows creating.
        actions={list.data && shown.length === 0 ? undefined : createButton}
      />
      <TabList
        role="tablist"
        aria-labelledby={headingId}
        value={tab}
        onChange={(next) => setTab(next as TabId)}
        hasDivider
      >
        <Tab
          id={tabId("organisation")}
          value="organisation"
          label={tabLabel(t("operational_messages_tab_organisation"), organisation)}
          icon={<Building2 aria-hidden="true" className="size-4" />}
          panelId={panelId("organisation")}
        />
        <Tab
          id={tabId("targeted")}
          value="targeted"
          label={tabLabel(t("operational_messages_tab_targeted"), targeted)}
          icon={<Target aria-hidden="true" className="size-4" />}
          panelId={panelId("targeted")}
        />
      </TabList>
      {(["organisation", "targeted"] as const).map((value) => (
        <div
          key={value}
          role="tabpanel"
          id={panelId(value)}
          aria-labelledby={tabId(value)}
          hidden={tab !== value}
          className="flex flex-col gap-6"
        >
          {tab === value && (
            <QueryStateBoundary query={list} rows={4}>
              {() =>
                shown.length === 0 ? (
                  <EmptyState
                    icon={<Megaphone />}
                    hue="orange"
                    title={t("operational_messages_empty_title")}
                    description={t("operational_messages_empty_desc")}
                    actions={createButton}
                  />
                ) : (
                  <MessageTable
                    messages={shown}
                    labelledBy={tabId(value)}
                    showTarget={value === "targeted"}
                    showCreatedBy={value === "targeted"}
                    onEdit={flow.edit}
                    onDelete={flow.remove}
                  />
                )
              }
            </QueryStateBoundary>
          )}
        </div>
      ))}
      {flow.dialogs}
    </div>
  );
}
