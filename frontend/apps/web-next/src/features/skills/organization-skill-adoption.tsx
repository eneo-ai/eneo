import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "@/lib/link";
import { useTranslations } from "use-intl";
import { useId, useRef, useState, type SubmitEvent } from "react";
import {
  TableSelectionToolbar,
  pixel,
  proportional,
  type TableColumn
} from "@astryxdesign/core/Table";
import { Table } from "@/components/astryx/table";
import { TableFrame } from "@/components/composites/table-frame";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { useFocusRescue } from "@/lib/focus-rescue";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ListError, LoadMore, QueryStateBoundary } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { cursorPagination, flattenPages } from "@/lib/api/pagination";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import {
  organizationSkillAdoptionSummaryQuery,
  ORGANIZATION_SKILLS_KEY,
  SKILL_SELECTION_LIMIT
} from "./organization-skills";

type Skill = Schema<"OrganizationSkillPublic">;
type Resource = Schema<"SkillAdoptionResourcePublic">;
type KindFilter = "all" | "assistant" | "app";
type DriftFilter = "all" | "current" | "behind";

function resourceKey(resource: Resource) {
  return `${resource.kind}:${resource.resource_id}`;
}
function selectedIds(resources: Resource[]) {
  return {
    assistant_ids: resources
      .filter((resource) => resource.kind === "assistant")
      .map((resource) => resource.resource_id),
    app_ids: resources
      .filter((resource) => resource.kind === "app")
      .map((resource) => resource.resource_id)
  };
}

export function OrganizationSkillAdoption({
  skill,
  rolloutRunning = false
}: {
  skill: Skill;
  rolloutRunning?: boolean;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const [searchInput, setSearchInput] = useState("");
  const search = useDebouncedValue(searchInput.trim());
  const selectionPending = searchInput.trim() !== search;
  const [kind, setKind] = useState<KindFilter>("all");
  const [drift, setDrift] = useState<DriftFilter>("all");
  const [selected, setSelected] = useState<Resource[]>([]);
  const [action, setAction] = useState<"detach" | "advance" | "personal" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [receipt, setReceipt] = useState("");
  const resourcesHeadingId = useId();
  const searchRef = useRef<HTMLInputElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const rescue = useFocusRescue();
  const phone = usePhoneScreen();
  const path = { skill_id: skill.id };
  const effectiveDrift = skill.published_revision_number === null ? "all" : drift;
  if (skill.published_revision_number === null && drift !== "all") {
    setDrift("all");
    setSelected([]);
  }
  const bindings = useInfiniteQuery({
    queryKey: [...ORGANIZATION_SKILLS_KEY, skill.id, "adoption", search, kind, effectiveDrift],
    ...cursorPagination,
    queryFn: ({ pageParam, signal }) =>
      unwrap(
        browserApi.GET("/api/v1/skills/organization/{skill_id}/adoption/", {
          signal,
          params: {
            path,
            query: {
              limit: 100,
              cursor: pageParam,
              query: search || undefined,
              kind: kind === "all" ? undefined : kind,
              drift: effectiveDrift === "all" ? undefined : effectiveDrift
            }
          }
        })
      ),
    retry: false
  });
  const published = useQuery({
    queryKey: [...ORGANIZATION_SKILLS_KEY, skill.id, "published"],
    enabled: skill.published_revision_number !== null,
    queryFn: () =>
      unwrap(browserApi.GET("/api/v1/skills/catalogue/{skill_id}/", { params: { path } })),
    retry: false
  });
  const revisionId =
    skill.published_revision_number === skill.current_revision_number
      ? skill.current_revision_id
      : published.data?.revision_id;
  const adoption = useQuery(organizationSkillAdoptionSummaryQuery(skill.id));
  const summary = adoption.data?.summary ?? bindings.data?.pages[0]?.summary;
  const items = flattenPages(bindings.data?.pages);
  const filtered = Boolean(searchInput.trim() || kind !== "all" || effectiveDrift !== "all");
  const noResourceBindings = summary?.assistant_count === 0 && summary.app_count === 0;
  const empty = noResourceBindings && summary.personal_chat === null && items.length === 0;
  const showFilters = filtered || items.length > 0 || (summary != null && !noResourceBindings);
  const selectedKeys = new Set(selected.map(resourceKey));
  const selectable = items.slice(0, SKILL_SELECTION_LIMIT);
  const allSelected =
    selectable.length > 0 && selectable.every((item) => selectedKeys.has(resourceKey(item)));
  const selectedBehind = selected.filter((resource) => resource.drift === "behind");
  const canAdvance = Boolean(revisionId) && !skill.execution_blocked && !rolloutRunning;

  function searchSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    setSelected([]);
  }

  function toggle(resource: Resource, checked: boolean) {
    if (selectionPending) return;
    setSelected((current) =>
      checked
        ? [
            ...current.filter((item) => resourceKey(item) !== resourceKey(resource)),
            resource
          ].slice(0, SKILL_SELECTION_LIMIT)
        : current.filter((item) => resourceKey(item) !== resourceKey(resource))
    );
  }

  function clearSelection() {
    rescue(() => headingRef.current);
    setSelected([]);
  }

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: [...ORGANIZATION_SKILLS_KEY, skill.id] });
  }

  async function confirm() {
    if (!action || busy || rolloutRunning) return;
    setBusy(true);
    setError(null);
    try {
      if (action === "personal") {
        const pin = summary?.personal_chat;
        if (!pin || !revisionId) return;
        const result = await unwrap(
          browserApi.POST("/api/v1/skills/organization/{skill_id}/personal-chat/advance/", {
            params: { path },
            body: {
              expected_pinned_revision_id: pin.revision_id,
              expected_published_revision_id: revisionId
            }
          })
        );
        setReceipt(
          t("organization_skills_advance_announcement", {
            version: String(result.to_revision_number)
          })
        );
      } else if (action === "detach") {
        if (selected.length === 0) return;
        const result = await unwrap(
          browserApi.POST("/api/v1/skills/organization/{skill_id}/detach/", {
            params: { path },
            body: selectedIds(selected)
          })
        );
        setReceipt(
          t("organization_skills_adoption_detached_success", {
            assistants: String(result.assistant_count),
            apps: String(result.app_count)
          })
        );
        clearSelection();
      } else {
        if (!revisionId || !canAdvance || selected.length === 0) return;
        const ids = selectedIds(selectedBehind);
        let advanced = 0;
        let concurrent = 0;
        let incompatible = 0;
        const processed = new Set<string>();
        if (ids.assistant_ids.length) {
          const result = await unwrap(
            browserApi.POST("/api/v1/skills/organization/{skill_id}/assistants/advance/", {
              params: { path },
              body: {
                expected_published_revision_id: revisionId,
                cursor: null,
                assistant_ids: ids.assistant_ids
              }
            })
          );
          advanced += result.counts.advanced;
          concurrent += result.counts.concurrent_change;
          incompatible += result.counts.incompatible;
          result.outcomes.forEach((outcome) => processed.add(outcome.assistant_id));
        }
        if (ids.app_ids.length) {
          try {
            const result = await unwrap(
              browserApi.POST("/api/v1/skills/organization/{skill_id}/apps/advance/", {
                params: { path },
                body: {
                  expected_published_revision_id: revisionId,
                  cursor: null,
                  app_ids: ids.app_ids
                }
              })
            );
            advanced += result.counts.advanced;
            concurrent += result.counts.concurrent_change;
            incompatible += result.counts.incompatible;
            result.outcomes.forEach((outcome) => processed.add(outcome.app_id));
          } catch (cause) {
            if (!ids.assistant_ids.length) throw cause;
            setSelected(
              selected.filter(
                (resource) => resource.kind === "app" && ids.app_ids.includes(resource.resource_id)
              )
            );
            const unprocessed = selected.filter(
              (resource) => resource.kind !== "app" && !processed.has(resource.resource_id)
            ).length;
            setReceipt(
              `${t("organization_skills_adoption_advanced_success", {
                advanced: String(advanced),
                unprocessed: String(unprocessed),
                concurrent: String(concurrent),
                incompatible: String(incompatible)
              })} ${t("organization_skills_adoption_advance_partial")}`
            );
            setAction(null);
            await refresh();
            return;
          }
        }
        const unprocessed = selected.filter(
          (resource) => !processed.has(resource.resource_id)
        ).length;
        setReceipt(
          t("organization_skills_adoption_advanced_success", {
            advanced: String(advanced),
            unprocessed: String(unprocessed),
            concurrent: String(concurrent),
            incompatible: String(incompatible)
          })
        );
        clearSelection();
      }
      setAction(null);
      await refresh();
    } catch (cause) {
      setError(cause);
    } finally {
      setBusy(false);
    }
  }

  function resourceCounts(assistants: number, apps: number, personalChat: boolean) {
    const counts: string[] = [];
    if (assistants)
      counts.push(
        t(
          assistants === 1
            ? "organization_skills_usage_assistants"
            : "organization_skills_usage_assistants_plural",
          { count: String(assistants) }
        )
      );
    if (apps)
      counts.push(
        t(apps === 1 ? "organization_skills_usage_apps" : "organization_skills_usage_apps_plural", {
          count: String(apps)
        })
      );
    if (personalChat) counts.push(t("organization_skills_adoption_personal_chat_heading"));
    return counts.join(", ");
  }

  const version = (resource: Resource) =>
    t("organization_skills_version", { version: String(resource.revision_number) });
  const driftBadge = (resource: Resource) => (
    <Badge
      variant={resource.drift === "behind" ? "outline" : "secondary"}
      className="max-w-full whitespace-normal"
    >
      {t(`organization_skills_adoption_drift_${resource.drift}`)}
    </Badge>
  );
  const space = (resource: Resource) =>
    resource.owner_name != null
      ? `${t("organization_skills_adoption_personal_space")} · ${resource.owner_name}`
      : resource.space_name;
  const columns: TableColumn<Resource>[] = [
    {
      key: "select",
      width: pixel(60),
      header: (
        <label className="inline-flex min-h-11 min-w-11 items-center justify-center">
          <input
            type="checkbox"
            className="accent-primary size-4"
            disabled={selectionPending}
            aria-label={t("organization_skills_adoption_select_shown", {
              count: String(selectable.length)
            })}
            checked={allSelected}
            ref={(input) => {
              if (input) input.indeterminate = selected.length > 0 && !allSelected;
            }}
            onChange={(event) => setSelected(event.target.checked ? selectable : [])}
          />
        </label>
      ),
      renderCell: (resource) => {
        const checked = selectedKeys.has(resourceKey(resource));
        return (
          <label className="inline-flex min-h-11 min-w-11 items-center justify-center">
            <input
              type="checkbox"
              className="accent-primary size-4"
              aria-label={t("organization_skills_adoption_select_resource", {
                name: resource.name
              })}
              checked={checked}
              disabled={selectionPending || (selected.length >= SKILL_SELECTION_LIMIT && !checked)}
              onChange={(event) => toggle(resource, event.target.checked)}
            />
          </label>
        );
      }
    },
    {
      key: "name",
      width: proportional(2),
      header: t("organization_skills_adoption_resource_column"),
      renderCell: (resource) => (
        <div className="min-w-0 space-y-1 wrap-anywhere">
          <p className="font-medium">
            {resource.can_open === false ? (
              resource.name
            ) : (
              <Link
                className="inline-flex min-h-6 items-center underline-offset-2 hover:underline pointer-coarse:min-h-11"
                href={
                  resource.kind === "assistant"
                    ? `/spaces/${resource.space_id}/assistants/${resource.resource_id}/edit`
                    : `/spaces/${resource.space_id}/apps/${resource.resource_id}`
                }
              >
                {resource.name}
              </Link>
            )}
          </p>
          <p className="text-muted-foreground text-xs">
            {t(
              resource.kind === "assistant"
                ? "organization_skills_adoption_resource_assistant"
                : "organization_skills_adoption_resource_app"
            )}
            {phone && ` · ${space(resource)}`}
          </p>
          {phone && (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="tabular-nums">{version(resource)}</span>
              {driftBadge(resource)}
            </div>
          )}
        </div>
      )
    }
  ];
  if (!phone)
    columns.push(
      {
        key: "space",
        header: t("organization_skills_adoption_space_column"),
        width: proportional(1),
        renderCell: space
      },
      {
        key: "version",
        header: t("organization_skills_adoption_pinned_revision_column"),
        width: pixel(114),
        renderCell: version
      },
      {
        key: "status",
        header: t("organization_skills_adoption_status_column"),
        width: pixel(180),
        renderCell: driftBadge
      }
    );

  return (
    <section
      id="organization-skill-adoption-heading"
      className="min-w-0 scroll-mt-24 space-y-4"
      aria-labelledby={resourcesHeadingId}
    >
      <div>
        <h2
          id={resourcesHeadingId}
          ref={headingRef}
          tabIndex={-1}
          className="text-lg font-semibold"
        >
          {t("skills_section_bindings")}
        </h2>
        {summary && !empty && (
          <p className="text-muted-foreground text-sm">
            {t("skills_bindings_used_by", {
              resources: resourceCounts(
                summary.assistant_count,
                summary.app_count,
                Boolean(summary.personal_chat)
              )
            })}
          </p>
        )}
      </div>
      <p role="status" className={receipt ? "text-sm" : "sr-only"}>
        {receipt}
      </p>
      {showFilters && (
        <details className="min-w-0">
          <summary className="min-h-6 cursor-pointer text-sm font-medium pointer-coarse:min-h-11">
            {t(filtered ? "skills_bindings_filter_active" : "skills_bindings_filter")}
          </summary>
          <form
            className="mt-2 grid max-w-2xl min-w-0 gap-3 sm:grid-cols-2"
            role="search"
            onSubmit={searchSubmit}
          >
            <label className="grid min-w-0 gap-1 text-sm sm:col-span-2">
              {t("search")}
              <Input
                ref={searchRef}
                type="search"
                value={searchInput}
                className="min-w-0"
                placeholder={t("organization_skills_adoption_search_placeholder")}
                onChange={(event) => {
                  setSearchInput(event.target.value);
                  setSelected([]);
                }}
              />
            </label>
            <label className="grid min-w-0 gap-1 text-sm">
              {t("organization_skills_adoption_filter_kind_label")}
              <select
                className="w-full min-w-0 rounded-md border bg-transparent p-2 text-base pointer-coarse:min-h-11 md:pointer-fine:text-sm"
                value={kind}
                onChange={(event) => {
                  setKind(event.target.value as KindFilter);
                  setSelected([]);
                }}
              >
                <option value="all">{t("organization_skills_adoption_filter_kind_all")}</option>
                <option value="assistant">
                  {t("organization_skills_adoption_resource_assistant")}
                </option>
                <option value="app">{t("organization_skills_adoption_resource_app")}</option>
              </select>
            </label>
            {skill.published_revision_number !== null && (
              <label className="grid min-w-0 gap-1 text-sm">
                {t("organization_skills_adoption_filter_status_label")}
                <select
                  className="w-full min-w-0 rounded-md border bg-transparent p-2 text-base pointer-coarse:min-h-11 md:pointer-fine:text-sm"
                  value={drift}
                  onChange={(event) => {
                    setDrift(event.target.value as DriftFilter);
                    setSelected([]);
                  }}
                >
                  <option value="all">{t("organization_skills_adoption_filter_status_all")}</option>
                  <option value="current">{t("organization_skills_adoption_drift_current")}</option>
                  <option value="behind">{t("organization_skills_adoption_drift_behind")}</option>
                </select>
              </label>
            )}
            {filtered && (
              <Button
                type="button"
                variant="ghost"
                className="justify-self-start"
                onClick={() => {
                  rescue(() => searchRef.current ?? headingRef.current);
                  setSearchInput("");
                  setKind("all");
                  setDrift("all");
                  setSelected([]);
                }}
              >
                {t("organization_skills_adoption_clear_filters")}
              </Button>
            )}
          </form>
        </details>
      )}
      {selected.length > 0 && (
        <TableSelectionToolbar
          label={t("space_skills_actions")}
          selection={{
            selectedKeys,
            selectedCount: selected.length,
            hasSelection: true,
            clearSelection
          }}
          clearLabel={t("clear_selection")}
          renderSelectionLabel={() =>
            t("organization_skills_adoption_selection_count", {
              count: String(selected.length),
              limit: String(SKILL_SELECTION_LIMIT)
            })
          }
          startContent={
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                // eslint-disable-next-line eneo/no-busy-disabled-button -- a rollout runs in the background (its progress shows on the page); detaching waits for it.
                disabled={rolloutRunning}
                onClick={() => setAction("detach")}
              >
                {t("organization_skills_adoption_detach_selected")}
              </Button>
              {canAdvance && selectedBehind.length > 0 && (
                <Button size="sm" onClick={() => setAction("advance")}>
                  {t("organization_skills_adoption_advance_selected")}
                </Button>
              )}
            </>
          }
        />
      )}
      <QueryStateBoundary
        query={bindings}
        rows={3}
        loadingLabel={t("organization_skills_adoption_loading")}
        errorTitle={t("organization_skills_adoption_error_title")}
      >
        {() => (
          <>
            {empty ? (
              <div>
                <h3 className="font-medium">{t("organization_skills_adoption_empty_title")}</h3>
                <p className="text-muted-foreground text-sm">
                  {t("organization_skills_adoption_empty_description")}
                </p>
              </div>
            ) : items.length > 0 ? (
              <TableFrame>
                <Table
                  data={items}
                  idKey={resourceKey}
                  columns={columns}
                  aria-labelledby={resourcesHeadingId}
                  verticalAlign="top"
                />
              </TableFrame>
            ) : (
              (!noResourceBindings || filtered) && (
                <p className="text-muted-foreground text-sm">
                  {t(
                    filtered
                      ? "organization_skills_adoption_filtered_empty"
                      : "organization_skills_adoption_resources_empty"
                  )}
                </p>
              )
            )}
            {items.length > 0 &&
              bindings.data?.pages[0]?.matched_count != null &&
              (filtered || bindings.hasNextPage) && (
                <p className="text-muted-foreground text-sm tabular-nums">
                  {t("organization_skills_adoption_resources_shown", {
                    shown: String(items.length),
                    total: String(bindings.data.pages[0].matched_count)
                  })}
                </p>
              )}
            <LoadMore query={bindings} label={t("organization_skills_adoption_load_more")} />
          </>
        )}
      </QueryStateBoundary>
      {summary?.personal_chat && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t pt-3">
          <h3 className="text-sm font-medium">
            {t("organization_skills_adoption_personal_chat_heading")}
          </h3>
          <span className="text-sm tabular-nums">
            {t("organization_skills_version", {
              version: String(summary.personal_chat.revision_number)
            })}
          </span>
          <Badge variant="outline">
            {t(`organization_skills_adoption_drift_${summary.personal_chat.drift}`)}
          </Badge>
          {summary.personal_chat.revision_id !== revisionId && canAdvance && (
            <Button variant="outline" size="sm" onClick={() => setAction("personal")}>
              {t("organization_skills_adoption_personal_chat_advance_action")}
            </Button>
          )}
        </div>
      )}
      {summary && !empty && (
        <details className="border-t pt-3">
          <summary className="min-h-6 cursor-pointer text-sm font-medium pointer-coarse:min-h-11">
            {t("organization_skills_adoption_revision_breakdown_heading")}
          </summary>
          <dl className="mt-3 space-y-2 text-sm">
            {summary.revision_counts.map((entry) => (
              <div key={entry.revision_id} className="flex flex-wrap gap-x-3">
                <dt className="font-medium">
                  {t("organization_skills_version", { version: String(entry.revision_number) })}
                </dt>
                <dd>
                  {resourceCounts(
                    entry.assistant_count,
                    entry.app_count,
                    entry.personal_chat_pinned
                  )}
                </dd>
              </div>
            ))}
          </dl>
          <dl className="text-muted-foreground mt-3 flex flex-wrap gap-x-5 gap-y-1 text-sm">
            <div className="flex gap-2">
              <dt>{t("organization_skills_adoption_spaces_label")}</dt>
              <dd>{summary.distinct_space_count}</dd>
            </div>
            <div className="flex gap-2">
              <dt>{t("organization_skills_adoption_behind_label")}</dt>
              <dd>{summary.behind_published_count}</dd>
            </div>
          </dl>
          <p className="text-muted-foreground mt-3 text-xs">{t("skills_bindings_count_hint")}</p>
        </details>
      )}
      <AlertDialog
        open={action !== null}
        onOpenChange={(open) => {
          if (!open && !busy) {
            setAction(null);
            setError(null);
          }
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t(
                action === "detach"
                  ? "organization_skills_adoption_detach_title"
                  : action === "personal"
                    ? "organization_skills_advance_title"
                    : "organization_skills_adoption_advance_title"
              )}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {action === "personal"
                ? t("organization_skills_advance_description", {
                    pinned: String(summary?.personal_chat?.revision_number ?? ""),
                    published: String(skill.published_revision_number ?? "")
                  })
                : t(
                    action === "detach"
                      ? "organization_skills_adoption_detach_description"
                      : "organization_skills_adoption_advance_description",
                    { count: String(selected.length) }
                  )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          {action !== "personal" && (
            <ul className="max-h-52 divide-y overflow-y-auto text-sm">
              {selected.map((resource) => (
                <li key={resourceKey(resource)} className="py-2">
                  {resource.name}
                </li>
              ))}
            </ul>
          )}
          {error != null && (
            <ListError
              error={error}
              title={t(
                action === "detach"
                  ? "organization_skills_adoption_detach_error"
                  : "organization_skills_adoption_advance_error"
              )}
            />
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy}>{t("cancel")}</AlertDialogCancel>
            {/* Busy, it stays enabled so it keeps focus; confirm() ignores a second press. */}
            <Button
              variant={action === "detach" ? "destructive" : "default"}
              // eslint-disable-next-line eneo/no-busy-disabled-button -- a rollout runs in the background (its progress shows on the page); this change waits for it.
              disabled={rolloutRunning}
              aria-busy={busy || undefined}
              onClick={() => void confirm()}
            >
              {busy
                ? t(
                    action === "detach"
                      ? "organization_skills_adoption_detaching"
                      : "organization_skills_adoption_advancing"
                  )
                : t(
                    action === "detach"
                      ? "organization_skills_adoption_detach_selected"
                      : action === "personal"
                        ? "organization_skills_advance_confirm"
                        : "organization_skills_adoption_advance_selected"
                  )}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
