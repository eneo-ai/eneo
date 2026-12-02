import { Button as AstryxButton } from "@astryxdesign/core/Button";
import { useCollator } from "@astryxdesign/core/i18n";
import { MoreMenu } from "@astryxdesign/core/MoreMenu";
import { VisuallyHidden } from "@astryxdesign/core/VisuallyHidden";
import { useSuspenseQuery } from "@tanstack/react-query";
import { LayoutGrid, Pencil, SearchX, Trash2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useMemo, useRef, useState } from "react";
import { Table } from "@/components/astryx/table";
import {
  pixel,
  proportional,
  useTableSortable,
  useTableSortableState,
  type TableColumn
} from "@astryxdesign/core/Table";
import Link from "@/lib/link";
import { ResourceViewControls, useResourceView } from "@/features/spaces/resource-view";
import { EmptyState } from "@/components/composites/empty-state";
import { AREA_HUES } from "@/components/composites/icon-tile";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { iconUrl } from "@/components/composites/icon-field";
import { PageHeader } from "@/components/composites/page-header";
import { DockedActions } from "@/components/shell/docked-actions";
import { ResourceCard, ResourceCollection } from "@/components/composites/resource-tile";
import { useAppContext } from "@/components/providers/app-context";
import { useShell } from "@/components/shell/shell-context";
import { browserApi } from "@/lib/api/browser";
import { RemovalFocusScope } from "@/features/spaces/removal";
import { filterSpaceResources } from "@/features/spaces/resource-filter";
import { ResourceFilterInput } from "@/features/spaces/resource-filter-input";
import { spaceRouteId, spacesListQueryOptions, type SpaceSparse } from "@/features/spaces/space";
import { DeleteSpaceDialog } from "@/features/spaces/list/delete-space-dialog";

/** "3 assistenter · 1 app", from the counts the list endpoint includes. */
function spaceMeta(space: SpaceSparse, t: ReturnType<typeof useTranslations>): string[] {
  const applications = space.applications;
  if (!applications) return [];
  const assistants = applications.assistants.count + applications.group_chats.count;
  return [
    t("space_assistants_count", { count: assistants }),
    t("space_apps_count", { count: applications.apps.count })
  ];
}

/** The same permission-gated menu in cards, phone rows and the desktop table. */
function SpaceActions({
  space,
  onDelete
}: {
  space: SpaceSparse;
  onDelete: (space: SpaceSparse) => void;
}) {
  const t = useTranslations();
  const canEdit = space.permissions?.includes("edit");
  const canDelete = space.permissions?.includes("delete");
  if (!canEdit && !canDelete) return null;
  return (
    <MoreMenu
      label={t("space_more_actions_for", { name: space.name })}
      alignment="end"
      items={[
        ...(canEdit
          ? [
              {
                label: t("edit"),
                icon: <Pencil aria-hidden="true" />,
                href: `/spaces/${spaceRouteId(space)}/settings`
              }
            ]
          : []),
        ...(canDelete
          ? [
              {
                label: t("delete_space"),
                icon: <Trash2 aria-hidden="true" />,
                variant: "destructive" as const,
                onClick: () => onDelete(space)
              }
            ]
          : [])
      ]}
    />
  );
}

function SpaceCard({
  space,
  onDelete
}: {
  space: SpaceSparse;
  onDelete: (space: SpaceSparse) => void;
}) {
  const t = useTranslations();
  const description = space.description?.trim();

  return (
    <ResourceCard
      href={`/spaces/${spaceRouteId(space)}/overview`}
      name={space.name}
      tile={
        <EntityAvatar
          name={space.name}
          id={space.id}
          src={iconUrl(space.icon_id)}
          size="lg"
          className="size-9"
        />
      }
      description={description}
      meta={spaceMeta(space, t)}
      actions={<SpaceActions space={space} onDelete={onDelete} />}
    />
  );
}

/**
 * "Ytor": the shared spaces as cards with a filter. "Skapa yta" opens the
 * app's one create-space dialog (the shell hosts it for the SideNav "+" and
 * ⌘K too); deleting a space from its card menu moves focus to the heading.
 */
export function SpacesList({ title }: { title: string }) {
  const t = useTranslations();
  const { can } = useAppContext();
  const { openCreateSpace } = useShell();
  const { data: spaces } = useSuspenseQuery(spacesListQueryOptions(browserApi));
  const collator = useCollator();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [filter, setFilter] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<SpaceSparse | null>(null);

  // Personal and organization spaces have their own surfaces.
  const sharedSpaces = spaces
    .filter((space) => !space.personal && !space.organization)
    .sort((a, b) => collator.compare(a.name, b.name));
  const matchedSpaces = filterSpaceResources(sharedSpaces, filter);
  const { view, chooseView } = useResourceView("spaces", "list");
  const comparators = useMemo(
    () => ({ name: (a: SpaceSparse, b: SpaceSparse) => collator.compare(a.name, b.name) }),
    [collator]
  );
  const { sortedData: visibleSpaces, sortConfig } = useTableSortableState<SpaceSparse, "name">({
    data: matchedSpaces,
    comparators,
    defaultSort: [{ sortKey: "name", direction: "ascending" }],
    allowUnsortedState: false
  });
  const sort = useTableSortable<SpaceSparse, "name">(sortConfig);
  const columns: TableColumn<SpaceSparse>[] = [
    {
      key: "name",
      header: t("name"),
      width: proportional(1),
      sortable: true,
      renderCell: (space) => (
        // The card view's icon, so a space looks the same in both views.
        <span className="flex min-w-0 items-center gap-3">
          <EntityAvatar
            name={space.name}
            id={space.id}
            src={iconUrl(space.icon_id)}
            size="sm"
            className="shrink-0"
          />
          <Link
            href={`/spaces/${spaceRouteId(space)}/overview`}
            className="min-w-0 font-medium hover:underline pointer-coarse:inline-flex pointer-coarse:min-h-11 pointer-coarse:min-w-11 pointer-coarse:items-center"
          >
            {space.name}
          </Link>
        </span>
      )
    },
    {
      key: "actions",
      header: <VisuallyHidden>{t("actions")}</VisuallyHidden>,
      width: pixel(64),
      renderCell: (space) => <SpaceActions space={space} onDelete={setDeleteTarget} />
    }
  ];
  const canCreate = can("shared_spaces");
  const createButton = (
    <AstryxButton label={t("create_space")} variant="primary" onClick={openCreateSpace} />
  );

  return (
    <RemovalFocusScope target={headingRef}>
      <PageHeader
        title={title}
        headingRef={headingRef}
        description={t("space_list_description")}
        isDescriptionHiddenOnPhone
        actions={
          canCreate && sharedSpaces.length > 0 ? (
            <DockedActions label={t("space_list_actions")}>{createButton}</DockedActions>
          ) : undefined
        }
      />
      {sharedSpaces.length === 0 ? (
        <EmptyState
          icon={<LayoutGrid />}
          hue={AREA_HUES.spaces}
          title={t("space_list_empty_title")}
          description={
            canCreate ? t("space_list_empty_description") : t("space_list_empty_no_create")
          }
          actions={canCreate ? createButton : undefined}
        />
      ) : (
        <>
          <div className="phone:flex-nowrap flex flex-wrap items-center justify-between gap-3">
            <ResourceFilterInput
              className="phone:flex-1"
              value={filter}
              onChange={setFilter}
              label={t("space_list_filter_label")}
              placeholder={t("space_list_filter_placeholder")}
              resultCount={visibleSpaces.length}
            />
            <ResourceViewControls
              view={view}
              onViewChange={chooseView}
              sortConfig={sortConfig}
              options={[{ key: "name", label: t("name") }]}
            />
          </div>
          {visibleSpaces.length === 0 ? (
            <EmptyState
              isAnnounced={false}
              icon={<SearchX />}
              title={t("no_results_found")}
              isCompact
            />
          ) : (
            <ResourceCollection
              desktopList={
                view === "list" ? (
                  <Table
                    data={visibleSpaces}
                    columns={columns}
                    idKey="id"
                    aria-label={title}
                    plugins={{ sort }}
                  />
                ) : undefined
              }
            >
              {visibleSpaces.map((space) => (
                <SpaceCard key={space.id} space={space} onDelete={setDeleteTarget} />
              ))}
            </ResourceCollection>
          )}
        </>
      )}
      <DeleteSpaceDialog space={deleteTarget} onClose={() => setDeleteTarget(null)} />
    </RemovalFocusScope>
  );
}
