import { useCollator } from "@astryxdesign/core/i18n";
import { VisuallyHidden } from "@astryxdesign/core/VisuallyHidden";
import { Bot, SearchX, Users } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useMemo, useRef, useState } from "react";
import { EmptyState } from "@/components/composites/empty-state";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { iconUrl } from "@/components/composites/icon-field";
import { AREA_HUES } from "@/components/composites/icon-tile";
import { PageHeader } from "@/components/composites/page-header";
import { Table } from "@/components/astryx/table";
import {
  pixel,
  proportional,
  useTableSortable,
  useTableSortableState,
  type TableColumn,
  type TableSortComparator,
  type TableSortState
} from "@astryxdesign/core/Table";
import { ResourceGroup } from "@/components/composites/resource-group";
import { StatusLabel } from "@/components/composites/status-label";
import Link from "@/lib/link";
import { ResourceViewControls, useResourceView } from "@/features/spaces/resource-view";
import { ResourceCollection } from "@/components/composites/resource-tile";
import { DockedActions } from "@/components/shell/docked-actions";
import { RemovalFocusScope } from "@/features/spaces/removal";
import { filterSpaceResources } from "@/features/spaces/resource-filter";
import { ResourceFilterInput, useFilterShown } from "@/features/spaces/resource-filter-input";
import { useSpace } from "@/features/spaces/use-space";
import { chatPartnerHref, spaceChatItems, type ChatAppItem } from "./assistants";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { ChatAppActionScope } from "./actions";
import { CreateChatAppMenu } from "./create-menu";
import { ChatAppActions } from "./actions";
import { ChatAppTile, specialistRoleLabels } from "./tile";
import { specialistRelations } from "./specialists";
import { useSectionHeadingLevels } from "@/features/spaces/frame/space-frame";

const DEFAULT_SORT: TableSortState<"name" | "published"> = [
  { sortKey: "name", direction: "ascending" }
];

export function AssistantsPage() {
  const t = useTranslations();
  const levels = useSectionHeadingLevels();
  const { space, routeId, can } = useSpace();
  const collator = useCollator();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  // On a phone the title is for screen readers only (the space's active tab names the page), so
  // focus that a removal or an action needs to put somewhere goes to the visible page instead.
  const phone = usePhoneScreen();
  const focusTarget = phone ? panelRef : headingRef;
  const [filter, setFilter] = useState("");

  const items = useMemo(() => spaceChatItems(space, collator.compare), [space, collator]);
  const filterShown = useFilterShown(items.length);
  const [sort, setSort] = useState(DEFAULT_SORT);
  const matchedItems = useMemo(
    () => filterSpaceResources(items, filterShown ? filter : ""),
    [items, filter, filterShown]
  );
  const { view, chooseView } = useResourceView("assistants", "cards");
  const comparePublished = useCallback(
    (a: boolean, b: boolean) =>
      collator.compare(t(a ? "published" : "draft"), t(b ? "published" : "draft")),
    [collator, t]
  );
  const comparators = useMemo<Record<"name" | "published", TableSortComparator<ChatAppItem>>>(
    () => ({
      name: (a, b) => collator.compare(a.name, b.name),
      published: (a, b) => comparePublished(Boolean(a.published), Boolean(b.published))
    }),
    [collator, comparePublished]
  );
  const { sortedData: filteredItems, sortConfig } = useTableSortableState<
    ChatAppItem,
    "name" | "published"
  >({
    data: matchedItems,
    comparators,
    // As the filter: a list too short for the control keeps no order it cannot change.
    sort: filterShown ? sort : DEFAULT_SORT,
    onSortChange: setSort,
    allowUnsortedState: false
  });
  const sortPlugin = useTableSortable<ChatAppItem, "name" | "published">(sortConfig);
  const showStatus = !space.personal;
  const relations = specialistRelations(space);
  // The list view says in a column what a card says in its tokens, where any assistant has a role.
  const roleOf = (item: ChatAppItem) => {
    const role = specialistRoleLabels(item, relations, t);
    return [role.consults, role.consultedBy].filter((label) => label !== null);
  };
  const showRoles = items.some((item) => roleOf(item).length > 0);
  const groupByStatus = can("publish", "assistant");
  // The create control offers what may be created: assistants, group chats or both.
  const canCreate = can("create", "assistant") || can("create", "group_chat");

  const columns: TableColumn<ChatAppItem>[] = [
    {
      key: "name",
      header: t("name"),
      width: proportional(2),
      sortable: true,
      renderCell: (item) => (
        // The card view's icon, so a row looks the same in both views.
        <span className="flex min-w-0 items-center gap-3">
          <EntityAvatar
            name={item.name}
            id={item.id}
            src={iconUrl(item.icon_id)}
            icon={item.type === "group-chat" ? <Users aria-hidden="true" /> : undefined}
            size="sm"
            className="shrink-0"
          />
          <Link
            href={chatPartnerHref(routeId, item)}
            className="min-w-0 font-medium hover:underline"
          >
            {item.name}
          </Link>
        </span>
      )
    },
    ...(showRoles
      ? [
          {
            key: "specialists",
            header: t("specialists"),
            width: proportional(2),
            renderCell: (item: ChatAppItem) => (
              <span className="text-ax-text-secondary">{roleOf(item).join(" · ")}</span>
            )
          }
        ]
      : []),
    ...(showStatus
      ? [
          {
            key: "published",
            header: t("status"),
            width: proportional(1),
            sortable: true,
            renderCell: (item: ChatAppItem) => (
              <StatusLabel
                status={item.published ? "success" : "neutral"}
                label={t(item.published ? "published" : "draft")}
              />
            )
          }
        ]
      : []),
    {
      key: "actions",
      header: <VisuallyHidden>{t("actions")}</VisuallyHidden>,
      width: pixel(64),
      renderCell: (item) => <ChatAppActions item={item} />
    }
  ];
  const collection = (members: ChatAppItem[], status: boolean, title: string) => (
    <ResourceCollection
      desktopList={
        view === "list" ? (
          <Table
            data={members}
            columns={columns}
            idKey="id"
            aria-label={title}
            plugins={{ sort: sortPlugin }}
          />
        ) : undefined
      }
    >
      {members.map((item) => (
        <ChatAppTile key={item.id} item={item} showStatus={status} />
      ))}
    </ResourceCollection>
  );
  const groups = [true, false].map((published) => ({
    published,
    title: t(published ? "published" : "drafts"),
    members: filteredItems.filter((item) => Boolean(item.published) === published)
  }));
  if (sortConfig.sort[0]?.sortKey === "published") {
    const direction = sortConfig.sort[0].direction === "ascending" ? 1 : -1;
    groups.sort((a, b) => comparePublished(Boolean(a.published), Boolean(b.published)) * direction);
  }

  return (
    <RemovalFocusScope target={focusTarget}>
      <ChatAppActionScope focusTarget={focusTarget}>
        <div
          ref={panelRef}
          tabIndex={-1}
          className="focus-visible:outline-ring rounded-ax-element flex w-full flex-col gap-6 focus-visible:outline-2 focus-visible:outline-offset-4"
        >
          <PageHeader
            headingLevel={levels.title}
            headingRef={headingRef}
            title={t("assistants")}
            isTitleHiddenOnPhone
            actions={
              canCreate && items.length > 0 ? (
                <DockedActions label={t("space_assistants_actions")}>
                  <CreateChatAppMenu />
                </DockedActions>
              ) : undefined
            }
          />
          {items.length === 0 ? (
            <EmptyState
              icon={<Bot />}
              hue={AREA_HUES.assistants}
              title={t("space_assistants_empty_title")}
              description={t("space_assistants_empty_description")}
              headingLevel={levels.sub}
              actions={canCreate ? <CreateChatAppMenu /> : undefined}
            />
          ) : (
            <>
              {filterShown ? (
                <div className="phone:flex-nowrap flex flex-wrap items-center justify-between gap-3">
                  <ResourceFilterInput
                    className="phone:flex-1"
                    value={filter}
                    onChange={setFilter}
                    label={t("space_filter_assistants_label")}
                    placeholder={t("filter_assistants_placeholder")}
                    resultCount={filteredItems.length}
                  />
                  <ResourceViewControls
                    view={view}
                    onViewChange={chooseView}
                    sortConfig={sortConfig}
                    options={[
                      { key: "name", label: t("name") },
                      ...(showStatus ? [{ key: "published" as const, label: t("status") }] : [])
                    ]}
                  />
                </div>
              ) : null}
              {filteredItems.length === 0 ? (
                <EmptyState
                  isAnnounced={false}
                  icon={<SearchX />}
                  title={t("no_results_found")}
                  headingLevel={levels.sub}
                  isCompact
                />
              ) : groupByStatus ? (
                <div className="flex flex-col gap-6">
                  {groups.map((group) => (
                    <ResourceGroup
                      key={String(group.published)}
                      title={group.title}
                      headingLevel={levels.sub}
                      hidden={group.members.length === 0}
                    >
                      {collection(group.members, false, `${t("assistants")} · ${group.title}`)}
                    </ResourceGroup>
                  ))}
                </div>
              ) : (
                collection(filteredItems, showStatus, t("assistants"))
              )}
            </>
          )}
        </div>
      </ChatAppActionScope>
    </RemovalFocusScope>
  );
}
