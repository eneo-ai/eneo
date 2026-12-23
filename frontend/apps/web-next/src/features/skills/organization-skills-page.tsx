import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpenCheck, Plus, Search, Trash2 } from "lucide-react";
import Link from "@/lib/link";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { useLocale, useTranslations } from "use-intl";
import { useId, useRef, useState, type SubmitEvent } from "react";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  TableSelectionToolbar,
  pixel,
  proportional,
  type TableColumn
} from "@astryxdesign/core/Table";
import { Table } from "@/components/astryx/table";
import { TableFrame } from "@/components/composites/table-frame";
import { EmptyState } from "@/components/composites/empty-state";
import { useSearchDraft } from "@/lib/hooks/use-search-draft";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { useFocusRescue } from "@/lib/focus-rescue";
import { SkillActionsMenu } from "./skill-actions-menu";
import { PageHeader } from "@/components/composites/page-header";
import { ListError, LoadMore, QueryStateBoundary } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import { cursorPagination, flattenPages } from "@/lib/api/pagination";
import {
  isSkillInUse,
  ORGANIZATION_SKILLS_KEY,
  removalBlocked,
  removalRequest,
  selectedSkills,
  serverBlockingIds,
  SKILL_SELECTION_LIMIT,
  type OrganizationSkill,
  type SkillRemovalResult,
  type SkillUsage
} from "./organization-skills";
import { useSectionHeadingLevels } from "@/features/spaces/frame/space-frame";

const LIST_PATH = "/spaces/organization/skills";

function useUsageLabel() {
  const t = useTranslations();
  return (usage: SkillUsage) => {
    if (!isSkillInUse(usage)) return null;
    return [
      t(
        usage.assistant_count === 1
          ? "organization_skills_usage_assistants"
          : "organization_skills_usage_assistants_plural",
        { count: String(usage.assistant_count) }
      ),
      t(
        usage.app_count === 1
          ? "organization_skills_usage_apps"
          : "organization_skills_usage_apps_plural",
        { count: String(usage.app_count) }
      ),
      t(
        usage.distinct_space_count === 1
          ? "organization_skills_usage_spaces"
          : "organization_skills_usage_spaces_plural",
        { count: String(usage.distinct_space_count) }
      ),
      ...(usage.personal_chat_pinned ? [t("organization_skills_usage_personal_chat")] : [])
    ].join(" · ");
  };
}

export function skillRemovalMessage(
  result: SkillRemovalResult,
  t: ReturnType<typeof useTranslations>
): string {
  const count = String(result.removed_ids.length);
  const base =
    result.detached.assistant_count > 0 || result.detached.app_count > 0
      ? t("organization_skills_removed_detached_success", {
          count,
          assistants: String(result.detached.assistant_count),
          apps: String(result.detached.app_count)
        })
      : t("organization_skills_removed_success", { count });
  return result.detached.personal_chat_count > 0
    ? `${base} ${t("organization_skills_removed_personal_chat_updated")}`
    : base;
}

export function OrganizationSkillsPage() {
  const t = useTranslations();
  const levels = useSectionHeadingLevels();
  const phone = usePhoneScreen();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const rescue = useFocusRescue();
  const locale = useLocale();
  const router = useRouter();
  const searchParams = useSearchParams();
  const queryClient = useQueryClient();
  const search = searchParams.get("search")?.trim() ?? "";
  const removed = searchParams.get("removed") === "true";
  const { draft: searchInput, setDraft: setSearchInput } = useSearchDraft(search);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [removalTargets, setRemovalTargets] = useState<OrganizationSkill[]>([]);
  const [announcement, setAnnouncement] = useState("");
  const usageLabel = useUsageLabel();
  const headingId = useId();

  const skills = useInfiniteQuery({
    queryKey: [...ORGANIZATION_SKILLS_KEY, search, removed],
    ...cursorPagination,
    queryFn: ({ pageParam }) =>
      unwrap(
        browserApi.GET("/api/v1/skills/organization/", {
          params: { query: { cursor: pageParam, search: search || undefined, removed } }
        })
      ),
    retry: false
  });
  const items = flattenPages(skills.data?.pages);
  const chosen = selectedSkills(items, selectedIds);
  const selectable = items.slice(0, SKILL_SELECTION_LIMIT);
  const allSelected =
    selectable.length > 0 && selectable.every((item) => selectedIds.includes(item.id));

  function navigate(nextSearch: string, nextRemoved: boolean) {
    setSelectedIds([]);
    setRemovalTargets([]);
    const params = new URLSearchParams();
    if (nextSearch) params.set("search", nextSearch);
    if (nextRemoved) params.set("removed", "true");
    router.push(`${LIST_PATH}${params.size ? `?${params}` : ""}`);
  }

  function submitSearch(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    navigate(searchInput.trim(), removed);
  }

  function select(id: string, checked: boolean) {
    setSelectedIds((current) =>
      checked
        ? [...new Set([...current, id])].slice(0, SKILL_SELECTION_LIMIT)
        : current.filter((item) => item !== id)
    );
  }

  async function removedSkills(result: SkillRemovalResult) {
    rescue(() => headingRef.current);
    setRemovalTargets([]);
    setSelectedIds([]);
    setAnnouncement(skillRemovalMessage(result, t));
    await queryClient.invalidateQueries({ queryKey: ORGANIZATION_SKILLS_KEY });
  }

  function statusLabel(skill: OrganizationSkill) {
    if (skill.removed_at) return t("organization_skills_removed_status");
    if (skill.execution_blocked) return t("organization_skills_status_blocked");
    return t(`organization_skills_status_${skill.publication_state}`);
  }

  const firstSkill = !removed && !search && skills.isSuccess && items.length === 0;
  const create = (label: string) => (
    <Button asChild>
      <Link href={`${LIST_PATH}/new`}>
        <Plus aria-hidden="true" />
        {label}
      </Link>
    </Button>
  );
  const columns: TableColumn<OrganizationSkill>[] = [];
  if (!removed)
    columns.push({
      key: "select",
      width: pixel(60),
      header: (
        <label className="inline-flex min-h-11 min-w-11 items-center justify-center">
          <input
            type="checkbox"
            className="accent-primary size-4"
            aria-label={t("organization_skills_select_shown", { count: String(selectable.length) })}
            checked={allSelected}
            ref={(node) => {
              if (node) node.indeterminate = chosen.length > 0 && !allSelected;
            }}
            onChange={(event) =>
              setSelectedIds(event.target.checked ? selectable.map((item) => item.id) : [])
            }
          />
        </label>
      ),
      renderCell: (skill) => (
        <label className="inline-flex min-h-11 min-w-11 items-center justify-center">
          <input
            type="checkbox"
            className="accent-primary size-4"
            aria-label={t("organization_skills_select_skill", { name: skill.display_name })}
            checked={selectedIds.includes(skill.id)}
            disabled={chosen.length >= SKILL_SELECTION_LIMIT && !selectedIds.includes(skill.id)}
            onChange={(event) => select(skill.id, event.target.checked)}
          />
        </label>
      )
    });
  const status = (skill: OrganizationSkill) => (
    <Badge variant="outline" className="max-w-full whitespace-normal">
      {statusLabel(skill)}
    </Badge>
  );
  columns.push({
    key: "name",
    header: t("name"),
    width: proportional(2),
    renderCell: (skill) => (
      <div className="min-w-0 space-y-1 wrap-anywhere">
        <Link
          className="inline-flex min-h-6 items-center font-semibold hover:underline pointer-coarse:min-h-11"
          href={`${LIST_PATH}/${skill.id}`}
        >
          {skill.display_name}
        </Link>
        {phone ? (
          <div>{status(skill)}</div>
        ) : (
          <p className="text-muted-foreground text-xs">{skill.slug}</p>
        )}
        {skill.removed_at ? (
          <p className="text-muted-foreground text-xs">
            {t("organization_skills_removed_at", {
              time: new Date(skill.removed_at).toLocaleString(locale)
            })}
          </p>
        ) : (
          !phone && (
            <p className="text-muted-foreground text-xs">
              {usageLabel(skill.usage) ?? t("organization_skills_usage_none")}
            </p>
          )
        )}
      </div>
    )
  });
  if (!phone)
    columns.push(
      {
        key: "description",
        header: t("description"),
        width: proportional(2),
        renderCell: (skill) => skill.description
      },
      { key: "status", header: t("status"), width: proportional(1), renderCell: status },
      {
        key: "version",
        header: t("skills_library_revision_column"),
        width: proportional(1),
        renderCell: (skill) =>
          t("organization_skills_version", { version: skill.current_revision_number })
      },
      {
        key: "updated",
        header: t("skills_library_updated_column"),
        width: proportional(1),
        renderCell: (skill) =>
          new Date(skill.updated_at).toLocaleString(locale, {
            dateStyle: "short",
            timeStyle: "short"
          })
      }
    );
  if (!removed && !chosen.length)
    columns.push({
      key: "actions",
      header: <span className="sr-only">{t("actions")}</span>,
      width: pixel(58),
      renderCell: (skill) => (
        <SkillActionsMenu name={skill.display_name} onRemove={() => setRemovalTargets([skill])} />
      )
    });
  return (
    <div className="flex w-full flex-col gap-6 pb-16">
      {/* The page's title: the h1 beside the sidebar, an h2 under a phone's space header. */}
      <PageHeader
        headingLevel={levels.title}
        headingId={headingId}
        title={t("skills")}
        headingRef={headingRef}
        actions={
          !removed && !firstSkill && !skills.isPending
            ? create(t("skills_library_create"))
            : undefined
        }
      />
      <p className="text-muted-foreground max-w-3xl text-sm">
        {t("organization_skills_manage_intro")}
      </p>
      <nav className="flex gap-2" aria-label={t("organization_skills_filter_label")}>
        <Button
          variant={removed ? "ghost" : "secondary"}
          aria-current={!removed ? "page" : undefined}
          onClick={() => navigate(search, false)}
        >
          {t("organization_skills_current_filter")}
        </Button>
        <Button
          variant={removed ? "secondary" : "ghost"}
          aria-current={removed ? "page" : undefined}
          onClick={() => navigate(search, true)}
        >
          {t("organization_skills_removed_filter")}
        </Button>
      </nav>
      {removed && (
        <p className="text-muted-foreground text-sm">
          {t("organization_skills_removed_description")}
        </p>
      )}
      <p className={announcement ? "text-sm" : "sr-only"} role="status">
        {announcement}
      </p>
      {!firstSkill && (
        <form onSubmit={submitSearch} role="search" className="flex max-w-xl gap-2">
          <div className="relative min-w-0 flex-1">
            <Search className="text-muted-foreground absolute top-1/2 left-3 size-4 -translate-y-1/2" />
            <Input
              type="search"
              maxLength={200}
              className="pl-9"
              value={searchInput}
              aria-label={t("skills_library_search_placeholder")}
              placeholder={t("skills_library_search_placeholder")}
              onChange={(event) => setSearchInput(event.target.value)}
            />
          </div>
          <Button type="submit" variant="outline">
            {t("search")}
          </Button>
          {search && (
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setSearchInput("");
                navigate("", removed);
              }}
            >
              {t("clear")}
            </Button>
          )}
        </form>
      )}
      <QueryStateBoundary query={skills} rows={3}>
        {() =>
          items.length === 0 ? (
            <EmptyState
              headingLevel={levels.sub}
              icon={<BookOpenCheck />}
              title={t(
                removed && !search
                  ? "organization_skills_removed_empty"
                  : search
                    ? "skills_library_no_results"
                    : "organization_skills_empty_manage_title"
              )}
              description={firstSkill ? t("skills_catalogue_empty_hint") : undefined}
              actions={firstSkill ? create(t("skills_library_create_first")) : undefined}
            />
          ) : (
            <>
              {chosen.length > 0 && (
                <TableSelectionToolbar
                  label={t("space_skills_actions")}
                  selection={{
                    selectedKeys: new Set(chosen.map((skill) => skill.id)),
                    selectedCount: chosen.length,
                    hasSelection: true,
                    clearSelection: () => {
                      rescue(() => headingRef.current);
                      setSelectedIds([]);
                    }
                  }}
                  clearLabel={t("clear_selection")}
                  renderSelectionLabel={() =>
                    t("organization_skills_selection_count", {
                      count: String(chosen.length),
                      limit: String(SKILL_SELECTION_LIMIT)
                    })
                  }
                  startContent={
                    <Button variant="outline" onClick={() => setRemovalTargets(chosen)}>
                      <Trash2 aria-hidden="true" />
                      {t("organization_skills_remove_selected")}
                    </Button>
                  }
                />
              )}
              <TableFrame>
                <Table data={items} columns={columns} idKey="id" aria-labelledby={headingId} />
              </TableFrame>
              <LoadMore query={skills} label={t("load_more")} />
            </>
          )
        }
      </QueryStateBoundary>
      {removalTargets.length > 0 && (
        <SkillRemovalDialog
          key={removalTargets.map((skill) => skill.id).join(",")}
          skills={removalTargets}
          onClose={() => setRemovalTargets([])}
          onRemoved={removedSkills}
          onExclude={(ids) => {
            setSelectedIds((current) => current.filter((id) => !ids.includes(id)));
            setRemovalTargets((current) => current.filter((skill) => !ids.includes(skill.id)));
          }}
        />
      )}
    </div>
  );
}

export function SkillRemovalDialog({
  skills,
  onClose,
  onRemoved,
  onExclude
}: {
  skills: OrganizationSkill[];
  onClose: () => void;
  onRemoved: (result: SkillRemovalResult) => Promise<void>;
  onExclude: (ids: string[]) => void;
}) {
  const t = useTranslations();
  const usageLabel = useUsageLabel();
  const [busy, setBusy] = useState(false);
  const [detachBindings, setDetachBindings] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [serverBlocked, setServerBlocked] = useState<string[]>([]);
  const blockers = skills.filter(
    (skill) => removalBlocked(skill.usage) || serverBlocked.includes(skill.id)
  );
  const request = removalRequest(skills, detachBindings, serverBlocked);

  const bindingCount = skills.reduce(
    (total, { usage }) =>
      total + usage.assistant_count + usage.app_count + Number(usage.personal_chat_pinned),
    0
  );
  function confirmLabel() {
    if (busy) return t("organization_skills_removing");
    if (detachBindings && blockers.length > 0) {
      return serverBlocked.length > 0
        ? t("skills_detach_and_remove", { count: skills.length })
        : t("skills_detach_known_and_remove", { count: skills.length, bindings: bindingCount });
    }
    return skills.length === 1
      ? t("organization_skills_remove_action")
      : t("organization_skills_remove_confirm", { count: String(skills.length) });
  }

  async function remove() {
    if (busy || !request) return;
    setBusy(true);
    setError(null);
    try {
      const result = await unwrap(
        browserApi.POST("/api/v1/skills/organization/remove/", { body: request })
      );
      await onRemoved(result);
    } catch (cause) {
      setError(cause);
      if (cause instanceof EneoApiError && cause.code === 9051)
        setServerBlocked(serverBlockingIds(cause.details));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <AlertDialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <AlertDialogHeader>
          <AlertDialogTitle>
            {skills.length === 1
              ? t("organization_skills_remove_single_title")
              : t("organization_skills_remove_title", { count: String(skills.length) })}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("organization_skills_remove_description")}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="max-h-64 divide-y overflow-y-auto">
          {skills.map((skill) => (
            <li key={skill.id} className="py-3">
              <div className="flex flex-wrap items-center gap-2">
                <Link
                  className="text-sm font-medium underline"
                  href={`${LIST_PATH}/${skill.id}?section=bindings#bindings`}
                  onClick={(event) => {
                    if (busy) event.preventDefault();
                    else onClose();
                  }}
                >
                  {skill.display_name}
                </Link>
                {blockers.includes(skill) && (
                  <Badge variant="outline">{t("organization_skills_usage_in_use")}</Badge>
                )}
              </div>
              <p className="text-muted-foreground text-sm">
                {usageLabel(skill.usage) ?? t("organization_skills_usage_none")}
              </p>
              {serverBlocked.includes(skill.id) && (
                <p className="text-destructive text-sm">
                  {t("organization_skills_remove_new_binding")}
                </p>
              )}
            </li>
          ))}
        </ul>
        {blockers.length > 0 && (
          <Alert>
            <AlertTitle>
              {t(
                skills.length === 1
                  ? "organization_skills_remove_blocked_single_title"
                  : "organization_skills_remove_blocked_title"
              )}
            </AlertTitle>
            <AlertDescription>
              <p>
                {t(
                  skills.length === 1
                    ? "organization_skills_remove_blocked_single_description"
                    : "organization_skills_remove_blocked_description"
                )}
              </p>
              <label className="mt-3 flex items-start gap-2">
                <input
                  type="checkbox"
                  className="accent-primary mt-1 size-4"
                  checked={detachBindings}
                  disabled={busy}
                  onChange={(event) => setDetachBindings(event.target.checked)}
                />
                <span>
                  <span className="block text-sm font-medium">
                    {t("organization_skills_remove_detach_label")}
                  </span>
                  <span className="text-muted-foreground text-xs">
                    {t("organization_skills_remove_detach_description")}
                  </span>
                </span>
              </label>
              {!detachBindings && blockers.length < skills.length && (
                <Button
                  variant="outline"
                  size="sm"
                  className="mt-3"
                  onClick={() => onExclude(blockers.map((skill) => skill.id))}
                >
                  {t("organization_skills_remove_exclude_blocked", {
                    count: String(blockers.length)
                  })}
                </Button>
              )}
            </AlertDescription>
          </Alert>
        )}
        {error != null && <ListError error={error} title={t("organization_skills_remove_error")} />}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>{t("cancel")}</AlertDialogCancel>
          {/* Busy, it stays enabled so it keeps focus; remove() ignores a second press. */}
          <Button
            variant="destructive"
            className="h-auto min-h-9 whitespace-normal"
            disabled={!request}
            aria-busy={busy || undefined}
            onClick={() => void remove()}
          >
            {confirmLabel()}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
