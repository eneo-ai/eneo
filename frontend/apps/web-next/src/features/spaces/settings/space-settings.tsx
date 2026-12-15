import { Badge } from "@astryxdesign/core/Badge";
import { IconButton } from "@astryxdesign/core/IconButton";
import { Switch as SettingSwitch } from "@astryxdesign/core/Switch";
import { Banner } from "@astryxdesign/core/Banner";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "@/lib/link";
import { useRouter } from "@/lib/navigation";
import { useLocale, useTranslations } from "use-intl";
import { useEffect, useId, useRef, useState } from "react";
import {
  Bot,
  ChevronRight,
  KeyRound,
  Plug,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  TriangleAlert,
  Wrench
} from "lucide-react";
import { ConfirmDialog, ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { FieldProblem, fieldProblemProps } from "@/components/composites/field-problem";
import { IconField } from "@/components/composites/icon-field";
import { LoadingState } from "@/components/composites/loading-state";
import {
  blockingError,
  ListError,
  QueryStateBoundary,
  RefreshError
} from "@/components/composites/query-state";
import {
  SaveStatusIndicator,
  SaveStatusProvider,
  useSetSaveStatus
} from "@/components/composites/save-status";
import {
  SectionedSettings,
  type SettingsSection
} from "@/components/composites/sectioned-settings";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import {
  useAutosave,
  useAutosaveField,
  useDirtySaveStatus
} from "@/components/composites/use-autosave";
import { useAppContext } from "@/components/providers/app-context";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { toastApiError } from "@/lib/api/toast";
import { formatBytes } from "@/lib/format";
import { ResourceApiKeysSection } from "@/features/api-keys/resource-api-keys-section";
import {
  CAPABILITIES,
  capabilityBlockReason,
  readinessKey,
  toggleCapability
} from "@/features/capabilities/capabilities";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { mcpServersQueryOptions, mcpServerToolsQueryOptions } from "@/features/admin/mcp/mcp";
import {
  transcriptionServiceCatalogueQueryOptions,
  type TranscriptionServiceSummary
} from "@/features/admin/models/transcription-services";
import {
  securityClassificationsQueryOptions,
  type SecurityClassification
} from "@/features/admin/security-classifications/security-classifications";
import { parseRetentionDays } from "@/features/spaces/retention-days";
import { invalidateDeletedSpace, invalidateSpacesList, type Space } from "@/features/spaces/space";
import { editorSummaries } from "@/features/spaces/editor-summaries";
import { useSpace } from "@/features/spaces/use-space";
import { PageHeader } from "@/components/composites/page-header";
import {
  selectedVisibleMcpServerCount,
  spaceMcpSelection,
  spaceMcpServerChoices,
  setSpaceMcpServer,
  setSpaceMcpTool,
  type SpaceMcpSelection,
  type SpaceMcpServerChoice
} from "./space-mcp-selection";
import {
  type SpaceSecurityImpact,
  type SpaceSecurityImpactKey,
  securityImpactRows,
  securityImpactTotal
} from "./security-impact";
import { SpaceModelSelect, type ModelKind, type ModelSelectionChange } from "./space-model-select";
import { SpaceSpeakerServices } from "./space-speaker-services";
import { SpaceDeletionHint } from "@/features/spaces/list/delete-space-dialog";
import { useSectionHeadingLevels } from "@/features/spaces/frame/space-frame";

type SpaceUpdate = Schema<"PartialUpdateSpaceRequest">;
type SpaceUpdateRequest = SpaceUpdate | ((currentSpace: Space) => SpaceUpdate);
const SECURITY_IMPACT_LABEL_KEYS: Record<SpaceSecurityImpactKey, string> = {
  assistants: "assistants",
  group_chats: "group_chats",
  apps: "apps",
  services: "services",
  completion_models: "completion_models",
  embedding_models: "embedding_models",
  transcription_models: "transcription_models",
  mcp_servers: "mcp_servers",
  capabilities: "capabilities"
};

const sortedKey = (ids: Iterable<string>) => JSON.stringify([...ids].sort());
const modelKinds: ModelKind[] = ["completion", "embedding", "transcription"];

function modelIds(space: Space, kind: ModelKind): string[] {
  switch (kind) {
    case "completion":
      return space.completion_models.map((model) => model.id);
    case "embedding":
      return space.embedding_models.map((model) => model.id);
    case "transcription":
      return space.transcription_models.map((model) => model.id);
  }
}

function modelUpdate(kind: ModelKind, ids: string[]): SpaceUpdate {
  const refs = ids.map((id) => ({ id }));
  switch (kind) {
    case "completion":
      return { completion_models: refs };
    case "embedding":
      return { embedding_models: refs };
    case "transcription":
      return { transcription_models: refs };
  }
}

function useUpdateSpace() {
  const { space, routeId } = useSpace();
  const queryClient = useQueryClient();

  // Feedback is owned by the caller's autosave wrapper (useAutosave); this
  // mutation writes the server's full response to the detail cache.
  return useMutation({
    scope: { id: `space:${space.id}` },
    mutationFn: (request: SpaceUpdateRequest) => {
      let body: SpaceUpdate;
      if (typeof request === "function") {
        // A scoped mutation starts after earlier space writes have settled.
        const current = queryClient.getQueryData<Space>(["spaces", routeId]);
        if (!current) throw new Error("Space must be loaded before updating its settings");
        body = request(current);
      } else body = request;
      return unwrap(
        browserApi.PATCH("/api/v1/spaces/{id}/", {
          params: { path: { id: space.id } },
          body
        })
      );
    },
    onSuccess: async (saved) => {
      // PATCH returns the authoritative full space. An older GET must not
      // replace it while the detail query is being refreshed.
      await queryClient.cancelQueries({ queryKey: ["spaces", routeId], exact: true });
      queryClient.setQueryData(["spaces", routeId], saved);
      void invalidateSpacesList(queryClient);
    }
  });
}

function GeneralSection() {
  const t = useTranslations();
  const { space } = useSpace();
  const update = useUpdateSpace();

  const name = useAutosaveField({
    key: "space-name",
    value: space.name,
    save: (value) => update.mutateAsync({ name: value }),
    normalize: (value) => value.trim(),
    validate: (value) => value.length > 0
  });
  const description = useAutosaveField({
    key: "space-description",
    value: space.description ?? "",
    save: (value) => update.mutateAsync({ description: value })
  });
  const [nameVisited, setNameVisited] = useState(false);
  const nameProblem =
    nameVisited && !name.value.trim() ? t("shell_create_space_name_required") : null;

  return (
    <SettingsGroup title={t("general")}>
      <SettingsRow title={t("name")} description={t("space_name_description")} htmlFor="space-name">
        <Input
          id="space-name"
          value={name.value}
          onChange={(event) => name.setValue(event.target.value)}
          onBlur={() => {
            setNameVisited(true);
            void name.commit();
          }}
          {...fieldProblemProps("space-name", nameProblem)}
        />
        <FieldProblem id="space-name" problem={nameProblem} />
      </SettingsRow>
      <SettingsRow
        title={t("description")}
        description={t("space_description_description")}
        htmlFor="space-description"
      >
        <Textarea
          id="space-description"
          value={description.value}
          rows={4}
          onChange={(event) => description.setValue(event.target.value)}
          onBlur={() => description.commit()}
        />
      </SettingsRow>
      <SettingsRow title={t("avatar")} description={t("avatar_description")}>
        <IconField
          iconId={space.icon_id}
          onSave={(iconId) => update.mutateAsync({ icon_id: iconId })}
        />
      </SettingsRow>
      <StorageSection />
    </SettingsGroup>
  );
}

function StorageSection() {
  const t = useTranslations();
  const locale = useLocale();
  const { space } = useSpace();

  const categories = [
    { label: t("collections"), items: space.knowledge.groups.items },
    { label: t("websites"), items: space.knowledge.websites.items },
    { label: t("integrations"), items: space.knowledge.integration_knowledge_list.items }
  ].map((category) => ({
    label: category.label,
    size: category.items.reduce((sum, item) => sum + (item.metadata?.size ?? 0), 0)
  }));
  const total = categories.reduce((sum, category) => sum + category.size, 0);

  return (
    <SettingsRow title={t("storage")} description={t("storage_description")}>
      <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
        <span>
          <span className="font-medium">{t("total")}</span>: {formatBytes(total, locale)}
        </span>
        {categories.map((category) => (
          <span key={category.label}>
            <span className="font-medium">{category.label}</span>:{" "}
            {formatBytes(category.size, locale)}
          </span>
        ))}
      </div>
    </SettingsRow>
  );
}

function SecuritySection() {
  const t = useTranslations();
  const { space, can } = useSpace();
  const queryClient = useQueryClient();
  const update = useUpdateSpace();
  const autosave = useAutosave("security");
  const [loadingImpact, setLoadingImpact] = useState(false);
  const impactRequest = useRef<AbortController | null>(null);
  const [pendingImpact, setPendingImpact] = useState<{
    classification: SecurityClassification | null;
    impact: SpaceSecurityImpact | null;
  } | null>(null);
  useEffect(() => () => impactRequest.current?.abort(), []);

  const securityQuery = useQuery(securityClassificationsQueryOptions(browserApi));
  const security = securityQuery.data;
  const NONE = "__none__";
  const currentClassificationId = space.security_classification?.id ?? NONE;

  async function saveSecurityClassification(classification: SecurityClassification | null) {
    return autosave(async () => {
      const saved = await update.mutateAsync({
        security_classification: classification ? { id: classification.id } : null
      });
      await queryClient.invalidateQueries({ queryKey: ["ai-models", space.id], exact: true });
      return saved;
    });
  }

  async function requestSecurityClassificationChange(value: string) {
    if (
      !can("edit", "space") ||
      value === currentClassificationId ||
      loadingImpact ||
      update.isPending
    )
      return;
    const classification =
      security?.security_classifications.find((item) => item.id === value) ?? null;
    if (value === NONE) {
      setPendingImpact({ classification: null, impact: null });
      return;
    }
    if (!classification) return;
    const controller = new AbortController();
    impactRequest.current?.abort();
    impactRequest.current = controller;
    setLoadingImpact(true);
    try {
      const impact = await unwrap(
        browserApi.GET(
          "/api/v1/spaces/{id}/security_classification/{security_classification_id}/impact-analysis/",
          {
            params: { path: { id: space.id, security_classification_id: classification.id } },
            signal: controller.signal
          }
        )
      );
      if (!controller.signal.aborted) setPendingImpact({ classification, impact });
    } catch (error) {
      if (!controller.signal.aborted) toastApiError(error, t);
    } finally {
      if (impactRequest.current === controller) {
        impactRequest.current = null;
        setLoadingImpact(false);
      }
    }
  }

  async function confirmSecurityClassificationChange() {
    if (!pendingImpact || update.isPending || !can("edit", "space")) return;
    const result = await saveSecurityClassification(pendingImpact.classification);
    if (result !== undefined) setPendingImpact(null);
  }

  const pendingImpactRows = pendingImpact ? securityImpactRows(pendingImpact.impact) : [];
  const pendingImpactTotal = pendingImpact ? securityImpactTotal(pendingImpact.impact) : 0;

  return (
    <SettingsGroup title={t("security_and_privacy")}>
      <RefreshError queries={[securityQuery]} />
      {blockingError(securityQuery) ? (
        <ListError
          error={securityQuery.error}
          title={t("space_security_load_failed")}
          isRetrying={securityQuery.isFetching}
          onRetry={() => void securityQuery.refetch()}
        />
      ) : securityQuery.isPending ? (
        <LoadingState rows={1} />
      ) : null}
      {security?.security_enabled && (
        <SettingsRow
          title={t("security_classification")}
          description={t("security_classification_description")}
        >
          <Select
            value={currentClassificationId}
            disabled={!can("edit", "space") || update.isPending || loadingImpact}
            onValueChange={(value) => void requestSecurityClassificationChange(value)}
          >
            <SelectTrigger className="w-64" aria-label={t("security_classification")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NONE}>—</SelectItem>
              {security.security_classifications.map((classification) => (
                <SelectItem key={classification.id} value={classification.id}>
                  {classification.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <ConfirmDialogControlled
            open={pendingImpact !== null}
            onOpenChange={(open) => !open && setPendingImpact(null)}
            title={t("migration_impact")}
            description={t("migration_impact_title", { count: pendingImpactTotal })}
            confirmLabel={update.isPending ? t("saving") : t("confirm")}
            variant="default"
            pending={update.isPending}
            onConfirm={() => void confirmSecurityClassificationChange()}
          >
            <div className="flex flex-col gap-3">
              <p className="text-sm">
                <span className="font-medium">{t("security_classification")}: </span>
                {pendingImpact?.classification?.name ?? t("none")}
              </p>
              <p className="text-sm font-medium">{t("affected_resources")}</p>
              {pendingImpactRows.length === 0 ? (
                <p className="text-ax-text-secondary text-sm">{t("none")}</p>
              ) : (
                <ul className="flex flex-col gap-3 text-sm">
                  {pendingImpactRows.map((row) => (
                    <li key={row.key}>
                      <p className="font-medium">
                        {t(SECURITY_IMPACT_LABEL_KEYS[row.key])}{" "}
                        <span className="tabular-nums">({row.count})</span>
                      </p>
                      <ul className="text-ax-text-secondary ms-5 list-disc">
                        {row.names.map((name, index) => (
                          <li key={`${name}-${index}`} className="break-words">
                            {row.key === "capabilities" ? t(name) : name}
                          </li>
                        ))}
                      </ul>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </ConfirmDialogControlled>
        </SettingsRow>
      )}
      <RetentionSection />
    </SettingsGroup>
  );
}

/**
 * The space's time: assistants and apps without their own time follow it, and it
 * caps its flows' run history, whose runs started under a time are removed by it.
 * Changing it takes the right to edit the space and the permission to manage
 * retention (the backend refuses everyone else); the rest read the value.
 *
 * It saves on blur like the other fields, but a time set where there was none, or a
 * shorter one, removes content for good, so it waits for a confirmation instead, and
 * a draft is never sent when the page is left (no unmount flush, unlike
 * `useAutosaveField`). That is decided on the time the page has, and each save sends
 * that time as `expected_data_retention_days`: the server refuses the save (409
 * `retention_time_changed`) when another administrator has changed the time since.
 * The page then drops the draft and reads the space again its usual way, so the field
 * shows the new time and a time typed again is decided on it.
 */
function RetentionSection() {
  const t = useTranslations();
  const { space, routeId, can } = useSpace();
  const managesRetention = useAppContext().can("retention_manage");
  const queryClient = useQueryClient();
  const update = useUpdateSpace();
  const autosave = useAutosave("retention-days");
  const setStatus = useSetSaveStatus();
  const announce = useAnnounce();
  const readOnlyHintId = useId();
  const editsSpace = can("edit", "space");
  const canEditRetention = editsSpace && managesRetention;
  const saved = space.data_retention_days ?? null;
  // Until the person edits it, the field shows the saved time.
  const [draft, setDraft] = useState<string | null>(null);
  const value = draft ?? saved?.toString() ?? "";
  const days = parseRetentionDays(value);
  const [daysVisited, setDaysVisited] = useState(false);
  // A time that removes content, waiting for its confirmation, and the time it was compared with.
  const [asked, setAsked] = useState<{ days: number; expected: number | null } | null>(null);
  // The dialog stays in the page after it closes, so its title keeps the days it asked about.
  const [askedDays, setAskedDays] = useState(0);
  if (asked !== null && asked.days !== askedDays) setAskedDays(asked.days);
  // What applies from now, after this page saved a time, and that time. The line shows only
  // while the space has that time, so a read that brings another administrator's change hides it.
  const [note, setNote] = useState<{ days: number | null; text: string } | null>(null);
  const fieldRef = useRef<HTMLInputElement>(null);
  useDirtySaveStatus("retention-days", days !== saved);

  const daysProblem = daysVisited && days === undefined ? t("space_retention_invalid") : null;

  /** Saves `next` in place of `expected`, the time it was compared with. */
  async function save(next: number | null, expected: number | null) {
    let changed = false;
    const result = await autosave(() =>
      update
        .mutateAsync({ data_retention_days: next, expected_data_retention_days: expected })
        .catch((error: unknown) => {
          // Changed by someone else: nothing was saved. The draft is dropped and the space is
          // read again its usual way, so the field shows the time read and nothing is sent
          // until a time is typed again, which is then decided on that time.
          if (error instanceof EneoApiError && error.reason === "retention_time_changed") {
            changed = true;
            setAsked(null);
            setDraft(null);
            void queryClient.invalidateQueries({ queryKey: ["spaces", routeId], exact: true });
          }
          throw error;
        })
    );
    // With the draft dropped nothing is left unsaved, so the header has no failure to link to
    // and leaving the page asks nothing; the toast said what happened. Cleared here, after
    // `autosave` has marked the field failed.
    if (changed) setStatus?.("retention-days", null);
    if (result === undefined) return false;
    // A value typed while the save ran stays the draft.
    setDraft((current) =>
      current !== null && parseRetentionDays(current) === next ? null : current
    );
    // The flows' effective times follow the new cap.
    void queryClient.invalidateQueries({ queryKey: ["flows"] });
    // The save stopped any read of the space on its way (`useUpdateSpace`), and such a read
    // can carry a time another administrator set after this one: read the space again.
    void queryClient.invalidateQueries({ queryKey: ["spaces", routeId], exact: true });
    // Runs in a personal space are not removed automatically: it says nothing of flows.
    const said = space.personal
      ? next === null
        ? t("space_retention_saved_personal_off")
        : t("space_retention_saved_personal_on", { days: next })
      : next === null
        ? t("space_retention_saved_off")
        : t("space_retention_saved_on", { days: next });
    // The space's cache already holds the saved answer (`useUpdateSpace`), so the line shows now.
    setNote({ days: next, text: said });
    announce(said);
    return true;
  }

  function commit() {
    if (draft === null || days === undefined || update.isPending) return;
    // Decided on the time the server last gave the page; the save carries it, and the
    // server refuses the save if it has changed since.
    if (days === saved) setDraft(null);
    else if (days !== null && (saved === null || days < saved)) setAsked({ days, expected: saved });
    else void save(days, saved);
  }

  return (
    <SettingsRow
      title={t("space_retention_title")}
      description={t(
        space.personal ? "space_retention_description_personal" : "space_retention_description"
      )}
      htmlFor="retention-days"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Input
          id="retention-days"
          ref={fieldRef}
          type="text"
          inputMode="numeric"
          className="w-32"
          value={value}
          placeholder={t("space_retention_no_limit_placeholder")}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={() => {
            setDaysVisited(true);
            commit();
          }}
          // Read-only, not disabled: it keeps focus, and a change typed while the time is
          // saved would otherwise be left unsaved.
          readOnly={update.isPending}
          disabled={!canEditRetention}
          {...fieldProblemProps(
            "retention-days",
            daysProblem,
            canEditRetention ? undefined : readOnlyHintId
          )}
        />
        <span className="text-muted-foreground text-sm">{t("days")}</span>
      </div>
      <FieldProblem id="retention-days" problem={daysProblem} />
      {note && note.days === saved ? (
        <p className="text-muted-foreground text-sm">{note.text}</p>
      ) : null}
      {!canEditRetention && (
        <p id={readOnlyHintId} className="text-muted-foreground text-sm">
          {editsSpace
            ? t("space_retention_needs_permission", {
                permission: t("permission_retention_manage")
              })
            : t("conversation_retention_space_admin_only")}
        </p>
      )}
      <ConfirmDialogControlled
        open={asked !== null}
        onOpenChange={(open) => {
          if (open) return;
          // Not confirmed: the saved time stays, in the field too.
          setAsked(null);
          setDraft(null);
        }}
        title={t("space_retention_shorten_title", { days: askedDays })}
        // Runs in a personal space are not removed automatically: it says nothing of runs.
        description={t(
          space.personal
            ? "space_retention_shorten_description_personal"
            : "space_retention_shorten_description"
        )}
        confirmLabel={t("space_retention_shorten_confirm")}
        pending={update.isPending}
        // Its blur asked: after a click elsewhere nothing focused opened it.
        returnFocusRef={fieldRef}
        onConfirm={() => {
          if (asked === null) return;
          // A failed save keeps the dialog, so the same time can be tried again; one refused
          // because the time changed closes it (`save`).
          void save(asked.days, asked.expected).then((done) => done && setAsked(null));
        }}
      />
    </SettingsRow>
  );
}

function ModelsSection() {
  const t = useTranslations();
  const { space, routeId } = useSpace();
  const queryClient = useQueryClient();
  const update = useUpdateSpace();
  const autosave = useAutosave("models");
  type ModelOverride = { ids: string[]; pending: boolean };
  type ModelOverrides = Partial<Record<ModelKind, ModelOverride>>;
  const [overrides, setOverrides] = useState<ModelOverrides>({});
  const overridesRef = useRef<ModelOverrides>({});
  const queueRef = useRef<ModelKind[]>([]);
  const drainingRef = useRef(false);
  const [failedKind, setFailedKind] = useState<ModelKind | null>(null);

  function setOverride(kind: ModelKind, value: ModelOverride) {
    const next = { ...overridesRef.current, [kind]: value };
    overridesRef.current = next;
    setOverrides(next);
  }

  // The PATCH scope serializes writes to this space. This queue also coalesces
  // rapid model clicks, so every new intent is visible and the latest one wins.
  async function drainModelChanges() {
    let failedRequest: ModelKind | null = null;
    const saved = await autosave(async () => {
      while (queueRef.current.length > 0) {
        const kind = queueRef.current.shift();
        if (!kind) continue;
        const entry = overridesRef.current[kind];
        if (!entry?.pending) continue;

        const requested = entry.ids;
        const response = await update.mutateAsync(modelUpdate(kind, requested)).catch((error) => {
          failedRequest = kind;
          throw error;
        });
        const accepted = modelIds(response, kind);
        const latest = overridesRef.current[kind];
        if (
          latest &&
          (sortedKey(latest.ids) === sortedKey(requested) ||
            sortedKey(latest.ids) === sortedKey(accepted))
        ) {
          queueRef.current = queueRef.current.filter((queued) => queued !== kind);
          // Keep the accepted value visible until useSpace receives the cache update.
          setOverride(kind, { ids: accepted, pending: false });
        } else if (latest && !queueRef.current.includes(kind)) {
          queueRef.current.push(kind);
        }
      }
      return true;
    });

    if (!saved) {
      queueRef.current = [];
      overridesRef.current = {};
      setOverrides({});
      setFailedKind(failedRequest);
      void queryClient.invalidateQueries({ queryKey: ["spaces", routeId], exact: true });
    }
    drainingRef.current = false;
    // A click can arrive while useAutosave is finishing, after the loop empties.
    if (queueRef.current.length > 0) {
      drainingRef.current = true;
      void drainModelChanges();
    }
  }

  function changeModels(kind: ModelKind, change: ModelSelectionChange) {
    const current = overridesRef.current[kind]?.ids ?? modelIds(space, kind);
    const next = change(current);
    if (sortedKey(next) === sortedKey(current)) return;
    setFailedKind(null);
    setOverride(kind, { ids: next, pending: true });
    if (!queueRef.current.includes(kind)) queueRef.current.push(kind);
    if (!drainingRef.current) {
      drainingRef.current = true;
      void drainModelChanges();
    }
  }

  useEffect(() => {
    const next = { ...overridesRef.current };
    let changed = false;
    for (const kind of modelKinds) {
      const entry = next[kind];
      if (entry && !entry.pending && sortedKey(entry.ids) === sortedKey(modelIds(space, kind))) {
        delete next[kind];
        changed = true;
      }
    }
    if (changed) {
      overridesRef.current = next;
      setOverrides(next);
    }
  }, [space, overrides]);

  const modelsQuery = useQuery({
    queryKey: ["ai-models", space.id],
    queryFn: () =>
      unwrap(browserApi.GET("/api/v1/ai-models/", { params: { query: { space_id: space.id } } }))
  });
  const models = modelsQuery.data;

  const completionModels = (models?.completion_models ?? []).filter(
    (model) => model.is_org_enabled && !model.migrated_to_model_id
  );
  const embeddingModels = (models?.embedding_models ?? []).filter((model) => model.is_org_enabled);
  const transcriptionModels = (models?.transcription_models ?? []).filter(
    (model) => model.is_org_enabled && !model.migrated_to_model_id
  );

  return (
    <SettingsGroup
      title={t("space_settings_models_title")}
      description={t("space_settings_models_description")}
    >
      <RefreshError queries={[modelsQuery]} />
      {blockingError(modelsQuery) ? (
        <ListError
          error={modelsQuery.error}
          title={t("space_models_load_failed")}
          isRetrying={modelsQuery.isFetching}
          onRetry={() => void modelsQuery.refetch()}
        />
      ) : modelsQuery.isPending ? (
        <LoadingState rows={3} />
      ) : null}
      {models ? (
        <>
          <SpaceModelSelect
            kind="completion"
            title={t("space_settings_chat_models")}
            description={t("space_settings_chat_models_description")}
            models={completionModels}
            selectedIds={overrides.completion?.ids ?? modelIds(space, "completion")}
            onChange={(change) => changeModels("completion", change)}
          />
          {failedKind === "completion" && (
            <Banner role="alert" status="error" title={t("space_models_save_failed")} />
          )}
          <SpaceModelSelect
            kind="embedding"
            isOrganization={space.organization}
            title={t("space_settings_embedding_models")}
            description={t("space_settings_embedding_models_description")}
            models={embeddingModels}
            selectedIds={overrides.embedding?.ids ?? modelIds(space, "embedding")}
            onChange={(change) => changeModels("embedding", change)}
          />
          {failedKind === "embedding" && (
            <Banner role="alert" status="error" title={t("space_models_save_failed")} />
          )}
          <SpaceModelSelect
            kind="transcription"
            title={t("space_settings_transcription_models")}
            description={t("space_settings_transcription_models_description")}
            models={transcriptionModels}
            selectedIds={overrides.transcription?.ids ?? modelIds(space, "transcription")}
            onChange={(change) => changeModels("transcription", change)}
          />
          {failedKind === "transcription" && (
            <Banner role="alert" status="error" title={t("space_models_save_failed")} />
          )}
        </>
      ) : null}
      <SpeakerServicesRow />
    </SettingsGroup>
  );
}

/**
 * The speaker identification services granted to the space, through the
 * space's one save path: each switch sends the whole list, built from the
 * space as the previous save left it, one change at a time. Flows in the
 * space read the same grants from the space (`transcription_services`).
 */
function SpeakerServicesRow() {
  const t = useTranslations();
  const { space, can } = useSpace();
  const update = useUpdateSpace();
  const autosave = useAutosave("speaker-services");
  const catalogue = useQuery(transcriptionServiceCatalogueQueryOptions(browserApi));
  const security = useQuery(securityClassificationsQueryOptions(browserApi));
  const [savingId, setSavingId] = useState<string | null>(null);
  const headingId = useId();
  // Read by a second press before the first one's render.
  const savingRef = useRef(false);

  async function toggle(service: TranscriptionServiceSummary, grant: boolean) {
    if (savingRef.current) return;
    savingRef.current = true;
    setSavingId(service.id);
    await autosave(() =>
      update.mutateAsync((latest) => {
        const current = latest.transcription_services;
        if (!current) throw new Error(t("speaker_service_space_load_failed"));
        const ids = current.map((granted) => granted.id).filter((id) => id !== service.id);
        return {
          transcription_services: (grant ? [...ids, service.id] : ids).map((id) => ({ id }))
        };
      })
    );
    savingRef.current = false;
    setSavingId(null);
  }

  // A card like the model cards beside it in this group.
  return (
    <section
      id="speaker-services"
      aria-labelledby={headingId}
      className="border-border flex scroll-mt-32 flex-col gap-3 rounded-lg border p-4"
    >
      <div>
        <h3 id={headingId} className="text-base font-semibold">
          {t("speaker_identification")}
        </h3>
        <p className="text-muted-foreground mt-1 text-sm">
          {t("speaker_service_space_description")}
        </p>
      </div>
      <QueryStateBoundary
        query={catalogue}
        rows={2}
        errorTitle={t("speaker_service_space_load_failed")}
      >
        {(services) => (
          <SpaceSpeakerServices
            services={services}
            links={space.transcription_services}
            spaceClassification={space.security_classification}
            // Until the setting is read (its own section reports a failure),
            // a classified space offers only what meets its class.
            securityEnabled={security.data?.security_enabled ?? true}
            canEdit={can("edit", "space")}
            savingId={savingId}
            onToggle={(service, grant) => void toggle(service, grant)}
          />
        )}
      </QueryStateBoundary>
    </section>
  );
}

function ToolsSection() {
  const t = useTranslations();
  return (
    <SettingsGroup title={t("space_settings_tools_title")}>
      <McpServersSection />
    </SettingsGroup>
  );
}

type SpaceMcpChange =
  | {
      kind: "server";
      server: Pick<SpaceMcpServerChoice, "id" | "name" | "tools">;
      enabled: boolean;
    }
  | { kind: "tool"; serverId: string; toolId: string; enabled: boolean };

function McpServersSection() {
  const t = useTranslations();
  const { space, routeId, can } = useSpace();
  const queryClient = useQueryClient();
  const update = useUpdateSpace();
  const autosave = useAutosave("mcp-servers");
  const servers = useQuery(mcpServersQueryOptions(browserApi));
  const confirmed = spaceMcpSelection(space.mcp_servers ?? []);
  const [optimistic, setOptimistic] = useState<SpaceMcpSelection | null>(null);
  const selection = optimistic ?? confirmed;
  const selectionRef = useRef<SpaceMcpSelection | null>(null);
  const version = useRef(0);

  function save(change: SpaceMcpChange) {
    const cached = queryClient.getQueryData<Space>(["spaces", routeId]);
    if (!cached) return;
    const current = selectionRef.current ?? spaceMcpSelection(cached.mcp_servers ?? []);
    if (change.kind === "tool" && !current.serverIds.includes(change.serverId)) return;
    const applyChange = (selection: SpaceMcpSelection) =>
      change.kind === "server"
        ? setSpaceMcpServer(selection, change.server, change.enabled)
        : setSpaceMcpTool(selection, change.toolId, change.enabled);
    const next = applyChange(current);
    const attempt = ++version.current;
    selectionRef.current = next;
    setOptimistic(next);
    void autosave(() =>
      update.mutateAsync((currentSpace) => {
        const next = applyChange(spaceMcpSelection(currentSpace.mcp_servers ?? []));
        return change.kind === "tool"
          ? { mcp_tools: next.tools }
          : {
              mcp_servers: next.serverIds.map((id) => ({ id })),
              ...(change.enabled ? { mcp_tools: next.tools } : {})
            };
      })
    ).then(() => {
      // A failed queued intent must recover the last confirmed response,
      // rather than a previous optimistic intent that may also have failed.
      if (version.current === attempt) {
        selectionRef.current = null;
        setOptimistic(null);
      }
    });
  }

  const candidates = spaceMcpServerChoices(servers.data ?? [], space.mcp_servers ?? []);
  const activeCount = selectedVisibleMcpServerCount(candidates, selection.serverIds);
  const canEdit = can("edit", "space");

  return (
    <SettingsRow
      id="mcp-servers"
      title={t("mcp_servers")}
      description={t("select_mcp_servers_description")}
    >
      <RefreshError queries={[servers]} />
      {blockingError(servers) ? (
        <ListError
          error={servers.error}
          title={t("space_mcp_servers_load_failed")}
          isRetrying={servers.isFetching}
          onRetry={() => void servers.refetch()}
        />
      ) : servers.isPending ? (
        <LoadingState rows={2} />
      ) : candidates.length === 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-muted-foreground text-sm">{t("enable_mcp_servers_in_admin")}</p>
          <Button asChild variant="outline" size="sm">
            <Link href="/admin/tools?tab=mcp-servers">{t("mcp_servers")}</Link>
          </Button>
        </div>
      ) : (
        <div className="flex flex-col gap-2" aria-busy={optimistic !== null || undefined}>
          <p
            className="text-muted-foreground text-sm"
            aria-label={t("mcp_servers_status_aria", {
              active: activeCount,
              total: candidates.length
            })}
          >
            {t("mcp_servers_active_count", { active: activeCount, total: candidates.length })}
          </p>
          <fieldset className="flex flex-col gap-2" aria-label={t("mcp_servers")}>
            {candidates.map((server) => {
              const reason = !server.is_available
                ? t(readinessKey(server.readiness_reason))
                : space.security_classification &&
                    (!server.security_classification ||
                      server.security_classification.security_level <
                        space.security_classification.security_level)
                  ? t("mcp_server_does_not_meet_security_classification")
                  : null;
              return (
                <SpaceMcpServerRow
                  key={server.id}
                  server={server}
                  selected={selection.serverIds.includes(server.id)}
                  settings={selection.tools}
                  canEdit={canEdit}
                  reason={reason}
                  onServerChange={(enabled, tools) => {
                    if (!canEdit || (enabled && reason)) return;
                    save({
                      kind: "server",
                      server: { id: server.id, name: server.name, tools },
                      enabled
                    });
                  }}
                  onToolChange={(id, enabled) => {
                    if (!canEdit || (enabled && reason)) return;
                    save({ kind: "tool", serverId: server.id, toolId: id, enabled });
                  }}
                />
              );
            })}
          </fieldset>
        </div>
      )}
    </SettingsRow>
  );
}

function SpaceMcpServerRow({
  server,
  selected,
  settings,
  canEdit,
  reason,
  onServerChange,
  onToolChange
}: {
  server: SpaceMcpServerChoice;
  selected: boolean;
  settings: Schema<"MCPToolSetting">[];
  canEdit: boolean;
  reason: string | null;
  onServerChange: (enabled: boolean, tools: SpaceMcpServerChoice["tools"]) => void;
  onToolChange: (id: string, enabled: boolean) => void;
}) {
  const t = useTranslations();
  const id = useId();
  const [expanded, setExpanded] = useState(false);
  const mounted = useRef(true);
  const readingForAddition = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  // A server's tools can be read before it is switched on, but chosen only after.
  const tools = useQuery({
    ...mcpServerToolsQueryOptions(browserApi, server.id),
    enabled: expanded && server.needsTools
  });
  const availableTools = [
    ...new Map([...server.tools, ...(tools.data ?? [])].map((tool) => [tool.id, tool])).values()
  ];
  const disabledReason = !canEdit ? t("tools_readiness_permission") : !selected ? reason : null;
  const hasTools = availableTools.length > 0 || server.needsTools;
  const toolsLockedReason =
    canEdit && !selected ? (reason ?? t("space_mcp_tools_enable_server_first")) : null;

  async function changeServer(enabled: boolean) {
    if (readingForAddition.current || !canEdit || (enabled && reason)) return;
    if (!enabled || !server.needsTools) {
      onServerChange(enabled, availableTools);
      return;
    }
    // Turning a server on saves a setting for each of its tools, so the catalog is read now:
    // a preview's copy may be old, and a read still running must not swallow the click.
    readingForAddition.current = true;
    try {
      const result = await tools.refetch();
      if (mounted.current && !result.isError && result.data) {
        onServerChange(true, result.data);
      }
    } finally {
      readingForAddition.current = false;
    }
  }

  return (
    <div className="border-border rounded-lg border p-3">
      <div className="flex items-start gap-2">
        <IconButton
          label={t("mcp_tools_for_server_aria", { name: server.name })}
          tooltip={t(expanded ? "governance_mcp_hide_tools" : "governance_mcp_show_tools")}
          icon={
            <ChevronRight aria-hidden="true" className={expanded ? "size-4 rotate-90" : "size-4"} />
          }
          variant="ghost"
          aria-expanded={expanded}
          aria-controls={hasTools ? `${id}-tools` : undefined}
          isDisabled={!hasTools}
          onClick={() => setExpanded((open) => !open)}
        />
        <EntityAvatar id={server.id} name={server.name} src={server.icon_url} />
        <div className="min-w-0 flex-1 space-y-2">
          <SettingSwitch
            label={server.name}
            labelPosition="start"
            labelSpacing="spread"
            width="100%"
            value={selected}
            onChange={(enabled) => void changeServer(enabled)}
            isDisabled={disabledReason !== null}
            disabledMessage={disabledReason ?? undefined}
            aria-describedby={reason ? `${id}-reason` : undefined}
            aria-busy={tools.isFetching || undefined}
          />
          {server.description && (
            <p className="text-muted-foreground text-sm">{server.description}</p>
          )}
          {server.tags && server.tags.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {server.tags.map((tag) => (
                <Badge key={tag} label={tag} />
              ))}
            </div>
          )}
          {reason && (
            <p id={`${id}-reason`} className="text-muted-foreground text-sm">
              {reason}
            </p>
          )}
          {!expanded && tools.isFetching && tools.data === undefined && <LoadingState rows={1} />}
          <RefreshError queries={[tools]} />
          {blockingError(tools) && (
            <ListError
              error={tools.error}
              isRetrying={tools.isFetching}
              onRetry={() => void tools.refetch()}
            />
          )}
          {expanded && hasTools && (
            <fieldset
              id={`${id}-tools`}
              aria-label={t("mcp_tools_for_server_aria", { name: server.name })}
              aria-describedby={toolsLockedReason && !reason ? `${id}-tools-locked` : undefined}
              className="border-border space-y-3 border-t pt-3"
            >
              {/* The row already states a reason the server cannot be switched on. */}
              {toolsLockedReason && !reason && (
                <p id={`${id}-tools-locked`} className="text-muted-foreground text-sm">
                  {toolsLockedReason}
                </p>
              )}
              {tools.isFetching && tools.data === undefined && <LoadingState rows={1} />}
              {availableTools.map((tool) => {
                const enabled =
                  settings.find((setting) => setting.tool_id === tool.id)?.is_enabled ?? false;
                const blocked = !canEdit
                  ? t("tools_readiness_permission")
                  : (toolsLockedReason ??
                    (!enabled
                      ? (reason ?? (tool.removed_from_remote ? t("not_available") : null))
                      : null));
                return (
                  <div key={tool.id} className="flex items-start gap-2.5">
                    <Wrench
                      aria-hidden="true"
                      className="text-ax-text-secondary mt-1 size-4 shrink-0"
                    />
                    <div className="min-w-0 flex-1 space-y-1">
                      <SettingSwitch
                        label={tool.title || tool.name}
                        labelPosition="start"
                        labelSpacing="spread"
                        width="100%"
                        value={enabled}
                        isDisabled={blocked !== null}
                        disabledMessage={blocked ?? undefined}
                        onChange={(next) => {
                          if (!blocked) onToolChange(tool.id, next);
                        }}
                      />
                      {tool.description && (
                        <p className="text-muted-foreground text-sm">{tool.description}</p>
                      )}
                      {tool.removed_from_remote && (
                        <p className="text-muted-foreground text-sm">{t("not_available")}</p>
                      )}
                    </div>
                  </div>
                );
              })}
            </fieldset>
          )}
        </div>
      </div>
    </div>
  );
}

function DangerSection() {
  const t = useTranslations();
  const { space, routeId } = useSpace();
  const router = useRouter();
  const queryClient = useQueryClient();

  const deleteSpace = useMutation({
    mutationFn: () =>
      unwrap(browserApi.DELETE("/api/v1/spaces/{id}/", { params: { path: { id: space.id } } })),
    onSuccess: () => {
      void invalidateDeletedSpace(queryClient, routeId);
      router.push("/spaces/list");
    },
    onError: (error) => toastApiError(error, t)
  });

  return (
    <SettingsGroup title={t("danger_zone")}>
      <SettingsRow title={t("delete_space")} description={t("delete_space_description")}>
        <div>
          <ConfirmDialog
            trigger={<Button variant="destructive">{t("delete_this_space")}</Button>}
            title={t("delete_space")}
            description={t("confirm_delete_space_message", { space: space.name })}
            confirmLabel={deleteSpace.isPending ? t("deleting") : t("confirm_deletion")}
            confirmValue={space.name}
            confirmValueLabel={t("enter_space_name_to_confirm")}
            pending={deleteSpace.isPending}
            onConfirm={() => deleteSpace.mutateAsync().then(() => undefined)}
          >
            {deleteSpace.isPending && <SpaceDeletionHint />}
          </ConfirmDialog>
        </div>
      </SettingsRow>
    </SettingsGroup>
  );
}

function SpaceApiKeysSection() {
  const { space } = useSpace();
  return <ResourceApiKeysSection scopeType="space" scopeId={space.id} resourceName={space.name} />;
}

function SpaceCapabilitiesSection() {
  const t = useTranslations();
  const { space, can } = useSpace();
  const update = useUpdateSpace();
  const autosave = useAutosave("capabilities");
  const selected = space.enabled_capabilities ?? [];

  return (
    <SettingsGroup title={t("capabilities")} description={t("space_capabilities_description")}>
      {CAPABILITIES.map((capability) => {
        const availability = space.available_capabilities?.find(
          (item) => item.purpose === capability.purpose
        );
        const enabled = selected.includes(capability.purpose);
        const blocked = capabilityBlockReason({
          enabled,
          spaceEnabled: true,
          available: availability?.available === true,
          modelSupportsTools: true
        });
        const hint = blocked
          ? t(readinessKey(availability?.reason ?? blocked))
          : t(capability.spaceHint);
        return (
          <div key={capability.purpose} className="flex items-center gap-3 rounded-lg border p-4">
            <capability.icon aria-hidden="true" className="text-muted-foreground size-5 shrink-0" />
            <div className="min-w-0 flex-1">
              <Label htmlFor={`space-${capability.purpose}`}>{t(capability.purpose)}</Label>
              <p className="text-muted-foreground text-sm">{hint}</p>
            </div>
            {/* Saving, it stays enabled so it keeps focus. A toggle meanwhile is
                ignored: each save sends the whole selection. */}
            <Switch
              id={`space-${capability.purpose}`}
              checked={enabled}
              disabled={!can("edit", "space") || blocked !== null}
              aria-busy={
                (update.isPending &&
                  typeof update.variables !== "function" &&
                  update.variables?.enabled_capabilities?.includes(capability.purpose) !==
                    enabled) ||
                undefined
              }
              onCheckedChange={() => {
                if (update.isPending) return;
                void autosave(() =>
                  update.mutateAsync({
                    enabled_capabilities: toggleCapability(selected, capability.purpose)
                  })
                );
              }}
            />
          </div>
        );
      })}
    </SettingsGroup>
  );
}

export function SpaceSettings() {
  const t = useTranslations();
  const levels = useSectionHeadingLevels();
  const { space, can } = useSpace();
  const summary = editorSummaries(t);
  const isOrgSpace = space.organization;
  const showDanger = !isOrgSpace && can("delete", "space");
  // A phone's index lists the sections under these headings (decision 21).
  const own = t("space_settings_group_space");
  const model = t("editor_group_model");
  const access = t("editor_group_access");
  const sections: SettingsSection[] = [
    ...(!isOrgSpace
      ? [
          {
            id: "general",
            label: t("general"),
            icon: SlidersHorizontal,
            group: own,
            summary: summary.description(space.description),
            node: <GeneralSection />
          },
          {
            id: "security",
            label: t("security_and_privacy"),
            icon: ShieldCheck,
            group: own,
            // No limit set says nothing: "Ytans gallring" is for what lives in a space.
            summary: space.data_retention_days
              ? summary.retention(space.data_retention_days)
              : undefined,
            node: <SecuritySection />
          }
        ]
      : []),
    {
      id: "models",
      label: t("space_settings_models_title"),
      icon: Bot,
      group: model,
      // Pending model overrides belong to one space; remount when navigating.
      node: <ModelsSection key={space.id} />
    },
    {
      id: "tools",
      label: t("space_settings_tools_title"),
      icon: Plug,
      group: model,
      node: <ToolsSection />
    },
    {
      id: "capabilities",
      label: t("capabilities"),
      icon: Sparkles,
      group: model,
      node: <SpaceCapabilitiesSection />
    },
    {
      id: "api-keys",
      label: t("api_keys"),
      icon: KeyRound,
      group: access,
      node: <SpaceApiKeysSection />
    },
    ...(showDanger
      ? [
          {
            id: "danger",
            label: t("danger_zone"),
            icon: TriangleAlert,
            // No group: deleting the space is not an access setting, and it stands apart.
            node: <DangerSection />
          }
        ]
      : [])
  ];

  return (
    <SaveStatusProvider>
      <SectionedSettings
        navigationLabel={t("settings")}
        sections={sections}
        // The space's own page bar sits above the index (a phone's settings are a page of the
        // space, not a pushed screen), so the index has none; a section has one back to it.
        phone={{ title: t("settings") }}
        // Under the space's header: on its line, like the space's other pages.
        isFramed
        header={
          <PageHeader
            headingLevel={levels.title}
            title={t("settings")}
            actions={<SaveStatusIndicator />}
            className="py-3"
          />
        }
      />
    </SaveStatusProvider>
  );
}
