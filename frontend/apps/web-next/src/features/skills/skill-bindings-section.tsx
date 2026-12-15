import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button as ActionButton } from "@astryxdesign/core/Button";
import { Banner } from "@astryxdesign/core/Banner";
import { ArrowDown, ArrowUp, Plus, RefreshCw, Unlink } from "lucide-react";
import Link from "@/lib/link";
import { useTranslations } from "use-intl";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { LeaveConfirmation } from "@/components/composites/leave-confirmation";
import { useFocusRescue } from "@/lib/focus-rescue";
import { SettingsGroup } from "@/components/composites/settings-rows";
import { useSetSaveStatus } from "@/components/composites/save-status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  blockingError,
  ListError,
  LoadMore,
  QueryStateBoundary,
  RefreshError
} from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { cursorPagination, flattenPages } from "@/lib/api/pagination";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { useSpace } from "@/features/spaces/use-space";
import {
  candidateRevisionId,
  candidateRevisionNumber,
  type SkillPreviewTarget,
  getSkillPreviewForRevision,
  isAttachable,
  loadSkillBindingCatalog,
  SkillPublicationChanged,
  type SkillCandidate
} from "./skill-binding-catalog";
import {
  activateBinding,
  appBindingPayload,
  appendBinding,
  bindingsFromSummaries,
  moveBinding,
  removeBinding,
  reviseBinding,
  type Binding,
  type BindingSummary
} from "./skill-bindings";
import { SkillForm } from "./skill-form";
import { SkillDependencies } from "./skill-dependencies";
import { skillReferenceCatalog } from "./skill-reference-catalog";
import { skillQueryKey } from "./skill-revisions";

type ResourceProps = {
  resource: "assistant" | "app";
  resourceId: string;
  canEdit: boolean;
  save: (bindings: Binding[]) => Promise<unknown>;
};

type EditorProps = {
  resource: "assistant" | "app" | "personal_chat";
  resourceId?: string;
  spaceId: string;
  organizationSpace: boolean;
  canEdit: boolean;
  canCreate: boolean;
  save?: (bindings: Binding[]) => Promise<unknown>;
  bindings?: Binding[];
  summaries?: BindingSummary[];
  onChange?: (bindings: Binding[]) => void;
  selectiveActivationEnabled?: boolean;
};

type Preview = Awaited<ReturnType<typeof getSkillPreviewForRevision>>;
type ReviewTarget = SkillPreviewTarget & { displayName: string; action: "add" | "upgrade" };
type PreviewState = { target: ReviewTarget } & (
  | { status: "loading" }
  | { status: "ready"; preview: Preview }
  | { status: "error"; error: unknown }
);
type DraftSnapshot = { source: unknown; baseline: Binding[]; draft: Binding[] };

function runtimeMessage(
  runtime: Schema<"AssistantSkillRuntimeSummary"> | null | undefined,
  t: ReturnType<typeof useTranslations>
) {
  if (!runtime) return t("skills_activation_runtime_no_model");
  switch (runtime.fallback_reason) {
    case "model_lacks_tool_calling":
      return t("skills_activation_runtime_model_lacks_tools");
    case "catalog_budget_exceeded":
      return t("skills_activation_runtime_catalog_budget");
    case "token_measurement_unavailable":
      return t("skills_activation_runtime_measurement_unavailable");
    case "selective_activation_disabled":
      return t("skills_activation_runtime_disabled");
    default:
      return t(
        runtime.effective_mode === "selective"
          ? "skills_activation_runtime_selective"
          : runtime.effective_mode === "always_only"
            ? "skills_activation_runtime_always_only"
            : "skills_activation_runtime_eager"
      );
  }
}

/** Resource adapter: keeps space permissions and resource save ownership outside the editor. */
export function SkillBindingsSection(props: ResourceProps) {
  const { space, can } = useSpace();
  return (
    <SkillBindingsEditor
      key={props.resourceId}
      {...props}
      spaceId={space.id}
      organizationSpace={space.organization}
      canCreate={can("create", "skill") && !space.organization}
    />
  );
}

/** Shared ordered, version-pinned editor, also used by the Personal Chat policy draft. */
export function SkillBindingsEditor({
  resource,
  resourceId = "",
  spaceId,
  organizationSpace,
  canEdit,
  canCreate,
  save,
  bindings,
  summaries: controlledSummaries,
  onChange,
  selectiveActivationEnabled
}: EditorProps) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const setSaveStatus = useSetSaveStatus();
  const key = [resource, resourceId, "skills"] as const;
  const configuration = useQuery({
    queryKey: key,
    queryFn: async () => {
      if (resource === "personal_chat") return { bindings: [], runtime: null };
      if (resource === "assistant")
        return unwrap(
          browserApi.GET(
            "/api/v1/spaces/{space_id}/assistants/{assistant_id}/skills/configuration/",
            { params: { path: { space_id: spaceId, assistant_id: resourceId } } }
          )
        );
      const bindings = await unwrap(
        browserApi.GET("/api/v1/spaces/{space_id}/apps/{app_id}/skills/", {
          params: { path: { space_id: spaceId, app_id: resourceId } }
        })
      );
      return { bindings, runtime: null };
    },
    enabled: resource !== "personal_chat",
    retry: false
  });
  const summaries: BindingSummary[] =
    resource === "personal_chat"
      ? (controlledSummaries ?? [])
      : (configuration.data?.bindings ?? []);
  const runtime = configuration.data?.runtime ?? null;
  const loaded = useMemo(
    () => bindingsFromSummaries(configuration.data?.bindings ?? []),
    [configuration.data]
  );
  const [editing, setEditing] = useState<DraftSnapshot | null>(null);
  const editingDirty =
    editing !== null && JSON.stringify(editing.draft) !== JSON.stringify(editing.baseline);
  const activeEdit = editing !== null && (editing.source === configuration.data || editingDirty);
  const baseline = activeEdit ? editing.baseline : loaded;
  const draft =
    resource === "personal_chat" ? (bindings ?? []) : activeEdit ? editing.draft : loaded;
  const dirty = resource !== "personal_chat" && JSON.stringify(draft) !== JSON.stringify(baseline);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<unknown>(null);
  const [announcement, setAnnouncement] = useState("");
  const [showPicker, setShowPicker] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [created, setCreated] = useState<SkillCandidate[]>([]);
  const [review, setReview] = useState<PreviewState | null>(null);
  const preview = review?.status === "ready" ? review.preview : null;
  const previewError = review?.status === "error" ? review.error : null;
  const saveStatusId = useId();
  const reviewTitle = useRef<HTMLHeadingElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const rescue = useFocusRescue();
  const [createOpen, setCreateOpen] = useState(false);
  const [createDirty, setCreateDirty] = useState(false);
  const saveButton = useRef<HTMLButtonElement>(null);
  const [revisionMetadata, setRevisionMetadata] = useState<Preview[]>([]);

  function setDraft(next: Binding[] | ((current: Binding[]) => Binding[])) {
    // The last announcement no longer describes the draft.
    setAnnouncement("");
    if (resource === "personal_chat") {
      onChange?.(typeof next === "function" ? next(bindings ?? []) : next);
      return;
    }
    setEditing((current) => {
      const currentDirty =
        current !== null && JSON.stringify(current.draft) !== JSON.stringify(current.baseline);
      const active = current !== null && (current.source === configuration.data || currentDirty);
      const currentBaseline = active ? current.baseline : loaded;
      const currentDraft = active ? current.draft : loaded;
      return {
        source: configuration.data,
        baseline: currentBaseline,
        draft: typeof next === "function" ? next(currentDraft) : next
      };
    });
  }

  useEffect(() => {
    if (!setSaveStatus) return;
    setSaveStatus(
      "skills",
      resource === "personal_chat"
        ? null
        : saving
          ? "saving"
          : saveError != null
            ? "error"
            : dirty
              ? "dirty"
              : null
    );
    return () => setSaveStatus("skills", null);
  }, [dirty, resource, saveError, saving, setSaveStatus]);

  const search = useDebouncedValue(searchInput.trim());

  const catalogue = useInfiniteQuery({
    queryKey: ["skill-binding-catalogue", spaceId, search],
    ...cursorPagination,
    queryFn: ({ pageParam }) =>
      loadSkillBindingCatalog({
        spaceId,
        organizationSpace,
        cursor: pageParam,
        search
      }),
    enabled: showPicker,
    retry: false
  });
  const catalogItems = useMemo(() => {
    const byId = new Map<string, SkillCandidate>();
    for (const skill of flattenPages(catalogue.data?.pages)) byId.set(skill.id, skill);
    for (const skill of created) byId.set(skill.id, skill);
    return [...byId.values()];
  }, [catalogue.data, created]);
  const choices = catalogItems.filter(
    (skill) => isAttachable(skill) && !draft.some((binding) => binding.skill_id === skill.id)
  );
  const canChooseOnDemand =
    resource === "personal_chat"
      ? selectiveActivationEnabled === true
      : resource === "assistant" && runtime?.fallback_reason === null;

  function moveRow(button: HTMLButtonElement, name: string, index: number, direction: -1 | 1) {
    const position = index + direction;
    if (!canEdit || position < 0 || position >= draft.length) return;
    rescue(() => button);
    setDraft((current) => moveBinding(current, index, direction));
    setAnnouncement(
      t("skills_moved_to_position", { name, position: position + 1, total: draft.length })
    );
  }

  async function openPreview(target: ReviewTarget) {
    // Each opening owns its response, even when the same skill is reopened.
    const request: PreviewState = { target, status: "loading" };
    setReview(request);
    try {
      const result = await getSkillPreviewForRevision(spaceId, target);
      setReview((current) =>
        current === request ? { target, status: "ready", preview: result } : current
      );
    } catch (error) {
      setReview((current) => (current === request ? { target, status: "error", error } : current));
    }
  }

  function applyPreview() {
    if (review?.status !== "ready" || !canEdit) return;
    const { target, preview } = review;
    if (target.action === "upgrade") {
      setDraft((value) => reviseBinding(value, preview.id, preview.revisionId));
      setAnnouncement(
        t("skills_revision_upgraded_announcement", {
          name: preview.displayName,
          revision: String(preview.revisionNumber)
        })
      );
      rescue(() => saveButton.current ?? addButton.current);
    } else {
      setDraft((value) => appendBinding(value, preview, resource !== "app"));
      setAnnouncement(t("skills_added_to_draft_announcement", { name: preview.displayName }));
      rescue(() => addButton.current);
      setShowPicker(false);
    }
    setRevisionMetadata((value) => [...value.filter((item) => item.id !== preview.id), preview]);
    setReview(null);
  }

  // Keep the focused action mounted when a save or discard clears the draft.
  async function saveDraft() {
    if (saving || !save || !canEdit || !dirty) return;
    setSaving(true);
    setSaveError(null);
    const submitted = draft.map((binding) => ({ ...binding }));
    try {
      await save(resource === "app" ? appBindingPayload(submitted) : submitted);
      setEditing((current) => ({
        source: configuration.data,
        baseline: submitted,
        draft: current?.draft ?? submitted
      }));
      setAnnouncement(t("skills_bindings_saved"));
      void queryClient.invalidateQueries({ queryKey: key });
    } catch (cause) {
      setSaveError(cause);
    } finally {
      setSaving(false);
    }
  }

  function discardDraft() {
    if (!dirty || saving) return;
    setAnnouncement(t("form_changes_discarded"));
    setEditing(null);
    setSaveError(null);
  }

  async function createSkill(value: Schema<"SkillCreateRequest">) {
    const skill = await unwrap(
      browserApi.POST("/api/v1/spaces/{space_id}/skills/", {
        params: { path: { space_id: spaceId } },
        body: value
      })
    );
    const candidate = { ...skill, source: "space" as const };
    setCreated((current) => [...current.filter((item) => item.id !== skill.id), candidate]);
    setDraft((current) =>
      appendBinding(
        current,
        { id: skill.id, revisionId: skill.current_revision_id },
        resource !== "app"
      )
    );
    setCreateDirty(false);
    setCreateOpen(false);
    setAnnouncement(
      t("skills_created_and_added_to_draft_announcement", { name: skill.display_name })
    );
    void queryClient.invalidateQueries({
      queryKey: skillQueryKey({ type: "space", spaceId })
    });
  }

  if (resource !== "personal_chat" && blockingError(configuration))
    return (
      <SettingsGroup title={t("skills")}>
        <ListError
          error={configuration.error}
          isRetrying={configuration.isFetching}
          onRetry={() => void configuration.refetch()}
        />
      </SettingsGroup>
    );
  if (resource !== "personal_chat" && configuration.isPending)
    return (
      <SettingsGroup title={t("skills")}>
        <p role="status">{t("loading")}</p>
      </SettingsGroup>
    );

  return (
    <SettingsGroup
      title={t(resource === "personal_chat" ? "governance_skills_heading" : "skills")}
      description={t(
        resource === "personal_chat"
          ? "governance_skills_section_description"
          : "skills_editor_description"
      )}
      headerEnd={
        <Badge variant="outline">
          {t("skills_binding_count", { count: String(draft.length) })}
        </Badge>
      }
    >
      <RefreshError queries={[configuration]} />
      <p className="text-muted-foreground text-sm">
        {t(
          resource === "personal_chat"
            ? "skills_binding_personal_chat_draft_description"
            : resource === "assistant"
              ? "skills_binding_assistant_draft_description"
              : "skills_binding_draft_description"
        )}
      </p>
      {resource === "personal_chat" && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-muted-foreground text-sm">
            {t("governance_skills_scope_description")}
          </p>
          <Button asChild variant="outline">
            <Link href="/spaces/organization/skills">{t("governance_manage_skills_action")}</Link>
          </Button>
        </div>
      )}
      {resource === "assistant" && (
        <Alert role="status">
          <AlertTitle>{runtimeMessage(runtime, t)}</AlertTitle>
          <AlertDescription>
            {t("skills_activation_runtime_saved_hint")}
            {runtime && (
              <span className="mt-1 block">
                {t("skills_activation_runtime_tokens", {
                  used: String(runtime.skill_context_tokens),
                  limit: String(runtime.skill_context_token_limit)
                })}
              </span>
            )}
          </AlertDescription>
        </Alert>
      )}
      {resource === "personal_chat" && (
        <Alert role="status">
          <AlertTitle>
            {t(
              selectiveActivationEnabled
                ? "skills_activation_runtime_policy_selective"
                : "skills_activation_runtime_disabled"
            )}
          </AlertTitle>
          <AlertDescription>
            {t("skills_activation_runtime_policy_validation_hint")}
          </AlertDescription>
        </Alert>
      )}
      {draft.length === 0 ? (
        <p className="text-muted-foreground text-sm">{t("skills_no_bindings")}</p>
      ) : (
        <ol className="divide-y rounded-lg border" aria-label={t("skills_binding_order_label")}>
          {draft.map((binding, index) => {
            const summary = summaries.find((item) => item.skill_id === binding.skill_id);
            const candidate = catalogItems.find((item) => item.id === binding.skill_id);
            const metadata = revisionMetadata.find(
              (item) =>
                item.id === binding.skill_id && item.revisionId === binding.skill_revision_id
            );
            const name =
              metadata?.displayName ??
              (summary?.skill_revision_id === binding.skill_revision_id
                ? summary.display_name
                : undefined) ??
              candidate?.display_name ??
              summary?.display_name ??
              t("skills_unknown_skill");
            const description =
              metadata?.description ?? summary?.description ?? candidate?.description;
            const pinnedNumber =
              metadata?.revisionNumber ??
              (summary?.skill_revision_id === binding.skill_revision_id
                ? summary.revision_number
                : candidate && candidateRevisionId(candidate) === binding.skill_revision_id
                  ? candidateRevisionNumber(candidate)
                  : undefined);
            const attachableId =
              summary?.attachable_revision_id ??
              (candidate ? candidateRevisionId(candidate) : null);
            const attachableNumber =
              summary?.attachable_revision_number ??
              (candidate ? candidateRevisionNumber(candidate) : null);
            const newerRevision =
              attachableId &&
              attachableId !== binding.skill_revision_id &&
              (!metadata ||
                attachableNumber === null ||
                attachableNumber > metadata.revisionNumber);
            const blocked = summary?.execution_blocked ?? false;
            const active = summary?.is_active ?? (candidate ? isAttachable(candidate) : true);
            return (
              <li
                key={binding.skill_id}
                className="flex flex-col gap-3 p-4 sm:flex-row sm:items-start"
              >
                <Badge variant="outline" className="w-7 justify-center">
                  {index + 1}
                </Badge>
                <div className="min-w-0 flex-1 space-y-2">
                  <div>
                    <p className="font-medium">{name}</p>
                    {summary?.skill_revision_id === binding.skill_revision_id && (
                      <SkillDependencies dependencies={summary?.dependencies} />
                    )}
                    {description && <p className="text-muted-foreground text-sm">{description}</p>}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {pinnedNumber !== undefined && (
                      <Badge variant="outline">
                        {t("skills_revision_label", { revision: String(pinnedNumber) })}
                      </Badge>
                    )}
                    {blocked ? (
                      <Badge variant="destructive">{t("skills_execution_blocked_status")}</Badge>
                    ) : !active ? (
                      <Badge variant="outline">{t("skills_unavailable_status")}</Badge>
                    ) : null}
                    {newerRevision && attachableNumber !== null && !blocked && (
                      <Badge variant="secondary">
                        {t("skills_newer_revision_available", {
                          revision: String(attachableNumber)
                        })}
                      </Badge>
                    )}
                  </div>
                  {blocked && (
                    <p className="text-muted-foreground text-xs">
                      {t("skills_execution_blocked_binding_explanation")}
                    </p>
                  )}
                  {!active && !blocked && (
                    <p className="text-muted-foreground text-xs">
                      {t("skills_unavailable_binding_explanation")}
                    </p>
                  )}
                  {resource !== "app" && (
                    <label className="flex max-w-xs flex-col gap-1 text-sm">
                      {t("skills_activation_mode_label", { name })}
                      <select
                        className="border-input h-9 rounded-md border bg-transparent px-2 text-base pointer-coarse:min-h-11 md:pointer-fine:text-sm"
                        value={binding.activation_mode ?? "always"}
                        disabled={
                          !canEdit ||
                          blocked ||
                          (!canChooseOnDemand && (binding.activation_mode ?? "always") === "always")
                        }
                        onChange={(event) =>
                          setDraft((current) =>
                            activateBinding(
                              current,
                              binding.skill_id,
                              event.target.value === "on_demand" ? "on_demand" : "always"
                            )
                          )
                        }
                      >
                        <option value="always">{t("skills_activation_mode_always")}</option>
                        <option value="on_demand" disabled={!canChooseOnDemand}>
                          {t("skills_activation_mode_on_demand")}
                        </option>
                      </select>
                    </label>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1 sm:justify-end">
                  {newerRevision && active && !blocked && summary && (
                    <ActionButton
                      size="sm"
                      icon={<RefreshCw aria-hidden="true" />}
                      isDisabled={!canEdit}
                      label={t("skills_review_latest")}
                      aria-label={t("skills_review_latest_aria", { name })}
                      onClick={() =>
                        void openPreview({
                          action: "upgrade",
                          id: summary.skill_id,
                          source: summary.source,
                          revisionId: attachableId,
                          displayName: name
                        })
                      }
                    />
                  )}
                  {draft.length > 1 && (
                    <>
                      <Button
                        size="icon"
                        variant="ghost"
                        aria-label={t("skills_move_up_aria", { name })}
                        disabled={!canEdit}
                        aria-disabled={index === 0 || undefined}
                        className="aria-disabled:cursor-default aria-disabled:opacity-50 aria-disabled:hover:bg-transparent"
                        onClick={(event) => moveRow(event.currentTarget, name, index, -1)}
                      >
                        <ArrowUp className="size-4" />
                      </Button>
                      <Button
                        size="icon"
                        variant="ghost"
                        aria-label={t("skills_move_down_aria", { name })}
                        disabled={!canEdit}
                        aria-disabled={index === draft.length - 1 || undefined}
                        className="aria-disabled:cursor-default aria-disabled:opacity-50 aria-disabled:hover:bg-transparent"
                        onClick={(event) => moveRow(event.currentTarget, name, index, 1)}
                      >
                        <ArrowDown className="size-4" />
                      </Button>
                    </>
                  )}
                  <ActionButton
                    size="sm"
                    variant="ghost"
                    icon={<Unlink aria-hidden="true" />}
                    label={t("organization_skills_adoption_detach_selected")}
                    aria-label={t(`skills_detach_from_${resource}`, { name })}
                    isDisabled={!canEdit}
                    onClick={(event) => {
                      const row = event.currentTarget.closest("li");
                      const neighbour = row?.nextElementSibling ?? row?.previousElementSibling;
                      rescue(
                        () =>
                          neighbour?.querySelector<HTMLButtonElement>("[data-detach-skill]") ??
                          addButton.current
                      );
                      setDraft((current) => removeBinding(current, binding.skill_id));
                      setAnnouncement(t("skills_detached_from_draft", { name }));
                    }}
                    data-detach-skill=""
                  />
                </div>
              </li>
            );
          })}
        </ol>
      )}
      {canEdit && (
        <div className="flex flex-wrap gap-2">
          <Button
            ref={addButton}
            aria-expanded={showPicker}
            variant="outline"
            onClick={() => setShowPicker((value) => !value)}
          >
            {t("skills_add_existing")}
          </Button>
          {canCreate && (
            <Button variant="outline" onClick={() => setCreateOpen(true)}>
              <Plus className="size-4" />
              {t("skills_create_new")}
            </Button>
          )}
        </div>
      )}
      {showPicker && (
        <div className="space-y-3 rounded-lg border p-4">
          <Input
            type="search"
            value={searchInput}
            onChange={(event) => setSearchInput(event.target.value)}
            placeholder={t("skills_search_existing")}
            aria-label={t("skills_search_existing")}
          />
          <QueryStateBoundary query={catalogue} rows={3}>
            {() =>
              choices.length === 0 ? (
                <p className="text-muted-foreground text-sm">
                  {t(search ? "skills_search_no_results" : "skills_no_available")}
                </p>
              ) : (
                <ul className="max-h-72 divide-y overflow-y-auto">
                  {choices.map((skill) => (
                    <li key={skill.id}>
                      <button
                        type="button"
                        className="hover:bg-muted w-full rounded-md p-3 text-left"
                        onClick={() =>
                          void openPreview({
                            action: "add",
                            id: skill.id,
                            source: skill.source,
                            revisionId: candidateRevisionId(skill),
                            displayName: skill.display_name
                          })
                        }
                      >
                        <span className="font-medium">{skill.display_name}</span>
                        <span className="text-muted-foreground ml-2 text-xs">
                          {t("skills_revision_label", {
                            revision: String(candidateRevisionNumber(skill))
                          })}
                        </span>
                        <p className="text-muted-foreground text-sm">{skill.description}</p>
                        <span className="text-muted-foreground text-xs">
                          {t(
                            skill.source === "organization"
                              ? "skills_source_organization"
                              : "skills_source_space"
                          )}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )
            }
          </QueryStateBoundary>
          <LoadMore query={catalogue} label={t("load_more")} />
        </div>
      )}
      {resource !== "personal_chat" && (
        <div className="flex flex-wrap items-center gap-2 border-t pt-4">
          <Button
            ref={saveButton}
            disabled={!canEdit}
            variant={dirty ? "default" : "secondary"}
            className="aria-disabled:hover:bg-secondary aria-disabled:cursor-default"
            aria-disabled={!dirty || undefined}
            aria-describedby={!dirty ? saveStatusId : undefined}
            aria-busy={saving || undefined}
            onClick={() => void saveDraft()}
          >
            {saving ? t("saving") : t("skills_bindings_save")}
          </Button>
          <Button
            variant="ghost"
            className="aria-disabled:text-muted-foreground aria-disabled:cursor-default aria-disabled:hover:bg-transparent"
            aria-disabled={!dirty || saving || undefined}
            onClick={discardDraft}
          >
            {t("discard_changes")}
          </Button>
          <span id={saveStatusId} className={dirty ? "text-muted-foreground text-sm" : "sr-only"}>
            {t(dirty ? "skills_form_unsaved_status" : "form_nothing_to_save")}
          </span>
        </div>
      )}
      {resource !== "personal_chat" && saveError != null && (
        <ListError error={saveError} title={t("skills_bindings_save_error")} />
      )}
      <p role="status" className={announcement ? "text-sm" : "sr-only"}>
        {announcement}
      </p>
      {resource !== "personal_chat" && (
        <LeaveConfirmation active={dirty && !(createOpen && createDirty)} pathnameOnly />
      )}
      <Dialog
        open={review !== null}
        onOpenChange={(open) => {
          if (!open) setReview(null);
        }}
      >
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle ref={reviewTitle}>
              {t("skills_preview_title", {
                name: preview?.displayName ?? review?.target.displayName ?? t("skills")
              })}
            </DialogTitle>
            <DialogDescription>
              {t(
                review?.target.action === "upgrade"
                  ? "skills_review_update_description"
                  : "skills_preview_description"
              )}
            </DialogDescription>
          </DialogHeader>
          {review?.status === "loading" ? (
            <p role="status">{t("loading")}</p>
          ) : previewError instanceof SkillPublicationChanged ? (
            <Banner
              role="alert"
              status="warning"
              title={t("skills_preview_changed")}
              description={t("skills_preview_changed_description", {
                version: previewError.latest.revision_number
              })}
            />
          ) : previewError != null ? (
            <ListError error={previewError} title={t("skills_preview_load_error")} />
          ) : (
            preview && (
              <div className="space-y-3">
                <p>{preview.description}</p>
                <Badge variant="outline">
                  {t("skills_revision_label", { revision: String(preview.revisionNumber) })}
                </Badge>
                <pre
                  role="region"
                  aria-label={t("skills_preview_scroll_region")}
                  tabIndex={0}
                  className="bg-muted/40 max-h-[50dvh] overflow-y-auto rounded-lg border p-4 font-mono text-sm wrap-anywhere whitespace-pre-wrap"
                >
                  {preview.instructions}
                </pre>
              </div>
            )
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <ActionButton label={t("cancel")} onClick={() => setReview(null)} />
            {previewError instanceof SkillPublicationChanged && review ? (
              <ActionButton
                variant="primary"
                label={t("skills_review_latest")}
                onClick={() => {
                  reviewTitle.current?.focus();
                  if (showPicker) void catalogue.refetch();
                  void openPreview({
                    ...review.target,
                    revisionId: previewError.latest.id,
                    displayName: previewError.latest.display_name
                  });
                }}
              />
            ) : (
              <ActionButton
                variant="primary"
                isDisabled={!preview || !canEdit}
                onClick={applyPreview}
                label={t(
                  review?.target.action === "upgrade"
                    ? "skills_apply_revision_to_draft"
                    : "skills_add_to_draft"
                )}
              />
            )}
          </div>
        </DialogContent>
      </Dialog>
      <Dialog
        open={createOpen}
        onOpenChange={(open) => {
          if (!open && createDirty && !window.confirm(t("unsaved_changes_warning"))) return;
          setCreateOpen(open);
        }}
      >
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{t("skills_create_dialog_title")}</DialogTitle>
            <DialogDescription>{t("skills_create_dialog_description")}</DialogDescription>
          </DialogHeader>
          <Alert>
            <AlertTitle>{t("skills_create_immediate_title")}</AlertTitle>
            <AlertDescription>{t("skills_create_immediate_description")}</AlertDescription>
          </Alert>
          <SkillForm
            mode="create"
            onDirtyChange={setCreateDirty}
            onSubmit={createSkill}
            referenceCatalog={skillReferenceCatalog(
              organizationSpace ? { type: "organization" } : { type: "space", spaceId }
            )}
            referencePickerInline
          />
        </DialogContent>
      </Dialog>
    </SettingsGroup>
  );
}
