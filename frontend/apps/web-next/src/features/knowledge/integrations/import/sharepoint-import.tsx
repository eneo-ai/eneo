import { Button as AstryxButton } from "@astryxdesign/core/Button";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Spinner } from "@astryxdesign/core/Spinner";
import { TextInput } from "@/components/astryx/text-input";
import { KEYBOARD } from "@/components/astryx/keyboard-hints";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Cloud, Globe, Search } from "lucide-react";
import { flushSync } from "react-dom";
import { useLocale, useTranslations } from "use-intl";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  FieldProblem,
  fieldProblemProps,
  revealProblems
} from "@/components/composites/field-problem";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { useFocusRescue } from "@/lib/focus-rescue";
import { formatBytes } from "@/lib/format";
import { matchesSearch } from "@/lib/search";
import type { Schema } from "@/lib/api/models";
import { useJobs } from "@/features/jobs/use-jobs";
import { useSpace } from "@/features/spaces/use-space";
import { EmbeddingModelSelect } from "../../embedding-model-select";
import { trackImports } from "../import-completion";
import { sourceHref } from "../sources";
import { KNOWLEDGE_NAME_MAX_LENGTH } from "../knowledge-names";
import {
  integrationPreviewQueryOptions,
  type IntegrationPreview,
  type UserIntegration
} from "../queries";
import {
  DemoScenarioPicker,
  importScenarios,
  type ImportScenario
} from "@/features/integrations/sharepoint-demo";
import { demoSourceHref } from "@/features/integrations/sharepoint-demo-source";
import { VendorIcon } from "../vendor";
import { SharePointFolderTree } from "./folder-tree";
import { blockingError, RefreshError } from "@/components/composites/query-state";
import { ImportPreviewError } from "./preview-state";
import {
  buildBatchItems,
  buildSelectionKey,
  selectImportItems,
  type SelectedImportItem,
  type SelectedTreeItem
} from "./selection";

// CreateSpaceIntegrationKnowledgeBatchRequest accepts at most 50 items.
const MAX_SHAREPOINT_IMPORT_ITEMS = 50;
const IMPORT_SURFACE =
  "flex max-w-[calc(100%-2rem)] flex-col p-4 sm:max-w-[min(42rem,calc(100%-2rem))] sm:p-6";

/** One batch import, as the form hands it to the dialog that owns the request. */
type SharePointBatch = {
  embeddingModelId: string;
  wrapperName: string | undefined;
  items: ReturnType<typeof buildBatchItems>;
  /** Reports several created items together under this name. */
  batchName: string;
};

type PreviewCategory =
  "my_teams" | "public_teams_not_member" | "other_sites" | "onedrive" | "unknown";

const CATEGORY_ORDER: PreviewCategory[] = [
  "my_teams",
  "public_teams_not_member",
  "other_sites",
  "onedrive",
  "unknown"
];

function previewCategory(site: IntegrationPreview): PreviewCategory {
  if (site.type === "onedrive") return "onedrive";
  const category = site.category as PreviewCategory | null | undefined;
  return category && CATEGORY_ORDER.includes(category) ? category : "other_sites";
}

function categoryLabel(category: PreviewCategory, t: (key: string) => string): string {
  switch (category) {
    case "my_teams":
      return t("sharepoint_category_my_teams");
    case "public_teams_not_member":
      return t("sharepoint_category_public_teams_not_member");
    case "other_sites":
      return t("sharepoint_category_other_sites");
    case "onedrive":
      return "OneDrive";
    case "unknown":
      return t("sharepoint_category_unknown");
  }
}

/**
 * SharePoint import: pick a site (grouped by category), browse its tree,
 * select files/folders (nested picks deduped), name the wrapper when more
 * than one item is imported, then batch-import.
 */
export function SharePointImportDialog({
  open,
  onOpenChange,
  onBack,
  integration
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onBack?: () => void;
  integration: UserIntegration;
}) {
  const t = useTranslations();
  const { space, routeId } = useSpace();
  const queryClient = useQueryClient();
  const { trackJob } = useJobs();
  const userIntegrationId = integration.id ?? "";

  // Owned here, not by the form: a pending import outlives a close and reopen.
  const importBatch = useMutation({
    mutationFn: ({ embeddingModelId, wrapperName, items }: SharePointBatch) =>
      unwrap(
        browserApi.POST(
          "/api/v1/spaces/{id}/knowledge/integrations/add/{user_integration_id}/batch/",
          {
            params: { path: { id: space.id, user_integration_id: userIntegrationId } },
            body: { embedding_model: { id: embeddingModelId }, wrapper_name: wrapperName, items }
          }
        )
      ),
    onSuccess: (result, { batchName }) => {
      // Each created item's first sync is reported with its counts once its job
      // is over; several are reported together, under the first job's id.
      const created = result.items.filter((item) => item.status === "created" && item.job);
      const firstJob = created[0]?.job;
      const batch = created.length > 1 && firstJob ? { batchId: firstJob.id, batchName } : {};
      trackImports(
        created.flatMap((item) =>
          item.job && item.integration_knowledge_id
            ? [
                {
                  jobId: item.job.id,
                  knowledgeId: item.integration_knowledge_id,
                  name: item.name,
                  spaceRouteId: routeId,
                  ...batch
                }
              ]
            : []
        )
      );
      trackJob(result.items.flatMap((item) => (item.job ? [item.job] : [])));
      void queryClient.invalidateQueries({ queryKey: ["spaces", routeId] });
    },
    onError: (error) => toastApiError(error, t)
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className={IMPORT_SURFACE}>
        {/* DialogContent remounts on every opening, so each import starts over. */}
        <SharePointImportForm
          pending={importBatch.isPending}
          onImport={(batch) => importBatch.mutateAsync(batch)}
          onClose={() => onOpenChange(false)}
          onBack={onBack}
          integration={integration}
        />
      </DialogContent>
    </Dialog>
  );
}

export function SharePointImportDemo({
  initialScenario,
  onClose
}: {
  initialScenario: string;
  onClose: () => void;
}) {
  const t = useTranslations();
  const [scenario, setScenario] = useState<ImportScenario | "invalid">(
    () => importScenarios.find((s) => s === initialScenario) ?? "invalid"
  );
  const scenarioControl = useRef<HTMLDivElement>(null);
  const rescue = useFocusRescue();
  const picker = (
    <DemoScenarioPicker
      pickerRef={scenarioControl}
      value={scenario}
      scenarios={importScenarios}
      onChange={(next) => {
        rescue(
          () =>
            scenarioControl.current?.querySelector<HTMLButtonElement>('[role="combobox"]') ?? null
        );
        setScenario(next);
      }}
    />
  );
  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent className={IMPORT_SURFACE}>
        {scenario === "invalid" ? (
          <>
            <DialogTitle>{t("sharepoint_fixture_dialog_title")}</DialogTitle>
            {picker}
            <p>{t("sharepoint_fixture_scenario_invalid")}</p>
          </>
        ) : (
          <SharePointImportForm
            key={scenario}
            scenario={scenario}
            demoPicker={picker}
            pending={false}
            onClose={onClose}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function SharePointImportForm({
  pending,
  onImport,
  scenario,
  demoPicker,
  onClose,
  onBack,
  integration
}: { pending: boolean; onClose: () => void; onBack?: () => void } & (
  | { scenario: ImportScenario; demoPicker: ReactNode; integration?: never; onImport?: never }
  | {
      scenario?: never;
      demoPicker?: never;
      integration: UserIntegration;
      onImport: (
        batch: SharePointBatch
      ) => Promise<Schema<"CreateSpaceIntegrationKnowledgeBatchResponse">>;
    }
)) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  const { space, routeId } = useSpace();

  const stepHeading = useRef<HTMLHeadingElement>(null);
  const rescueFocus = useFocusRescue();
  const [result, setResult] =
    useState<Schema<"CreateSpaceIntegrationKnowledgeBatchResponse"> | null>(null);
  useEffect(() => {
    if (result)
      announce(
        t(
          result.created_count > 0
            ? "sharepoint_batch_import_partial"
            : "sharepoint_batch_import_all_failed",
          {
            created: String(result.created_count),
            total: String(result.items.length),
            failed: String(result.failed_count)
          }
        )
      );
  }, [announce, result, t]);
  const [search, setSearch] = useState("");
  const [showPublicTeams, setShowPublicTeams] = useState(true);
  const [site, setSite] = useState<IntegrationPreview | null>(null);
  const [selected, setSelected] = useState<SelectedImportItem[]>([]);
  const [wrapperName, setWrapperName] = useState("");
  const [embeddingModelId, setEmbeddingModelId] = useState<string | undefined>(
    space.embedding_models[0]?.id
  );
  const [submitted, setSubmitted] = useState(false);

  const [simulationCount, setSimulationCount] = useState<number | null>(null);
  const userIntegrationId = integration?.id ?? "";
  const preview = useQuery({
    ...integrationPreviewQueryOptions(browserApi, userIntegrationId, scenario),
    enabled: !!scenario || userIntegrationId.length > 0
  });

  const groups = useMemo(() => {
    const sites = preview.data ?? [];
    const filtered = sites
      .filter((entry) => matchesSearch([entry.name], search))
      .filter((entry) => showPublicTeams || previewCategory(entry) !== "public_teams_not_member");
    return CATEGORY_ORDER.map((category) => ({
      category,
      items: filtered
        .filter((entry) => previewCategory(entry) === category)
        .sort((a, b) => a.name.localeCompare(b.name))
    })).filter((group) => group.items.length > 0);
  }, [preview.data, search, showPublicTeams]);

  const hasPublicTeams = (preview.data ?? []).some(
    (entry) => previewCategory(entry) === "public_teams_not_member"
  );
  const settingsHref = space.personal ? "/account/integrations" : null;

  const requiresWrapperName = selected.length > 1;
  const wrapperNameMissing = requiresWrapperName && wrapperName.trim().length === 0;

  const noModels = !scenario && (space.embedding_models.length === 0 || !embeddingModelId);
  const selectionTooLarge = selected.length > MAX_SHAREPOINT_IMPORT_ITEMS;
  const itemsProblem = !site
    ? null
    : selected.length === 0
      ? t("form_problem_choose_sharepoint_items")
      : selectionTooLarge
        ? t("sharepoint_import_selection_limit", { limit: MAX_SHAREPOINT_IMPORT_ITEMS })
        : null;
  const visibleItemsProblem = submitted || selectionTooLarge ? itemsProblem : null;
  const wrapperNameProblem = wrapperNameMissing ? t("sharepoint_wrapper_name_missing_hint") : null;
  const shown = (problem: string | null) => (submitted ? problem : null);

  function chooseSite(next: IntegrationPreview | null) {
    flushSync(() => {
      setSite(next);
      setSelected([]);
      setWrapperName("");
      setSubmitted(false);
    });
    stepHeading.current?.focus();
  }

  function toggleSelect(item: SelectedTreeItem) {
    // A new selection starts over: a field it brings (the group name) shows
    // its problem only once Import is pressed again.
    setSubmitted(false);
    const key = buildSelectionKey(item);
    setSelected((current) =>
      current.some((entry) => entry.selectionKey === key)
        ? current.filter((entry) => entry.selectionKey !== key)
        : selectImportItems(current, [item])
    );
  }

  function updateImportName(key: string, name: string) {
    setSelected((current) =>
      current.map((entry) => (entry.selectionKey === key ? { ...entry, importName: name } : entry))
    );
  }

  function submit() {
    if (pending || !site) return;
    const target = noModels
      ? document.getElementById("sharepoint-no-models")
      : itemsProblem
        ? (document.querySelector<HTMLElement>("#sharepoint-tree input[type=checkbox]") ??
          document.getElementById("sharepoint-tree"))
        : wrapperNameProblem
          ? document.getElementById("sharepoint-wrapper-name")
          : null;
    if (noModels || itemsProblem || wrapperNameProblem) {
      revealProblems(() => setSubmitted(true), target);
      return;
    }
    if (scenario) {
      rescueFocus(() => stepHeading.current);
      setSimulationCount(selected.length);
      return;
    }
    if (!embeddingModelId) return;
    void onImport({
      embeddingModelId,
      wrapperName: requiresWrapperName ? wrapperName.trim() : undefined,
      items: buildBatchItems(
        { key: site.key, name: site.name, url: site.url, type: site.type },
        selected
      ),
      batchName: requiresWrapperName ? wrapperName.trim() : site.name
    })
      .then((result) => {
        rescueFocus(() => stepHeading.current);
        setResult(result);
      })
      .catch(() => {
        // The request owner reports errors; the mounted form retains the selection.
      });
  }

  const selectedKeys = new Set(selected.map((entry) => entry.selectionKey));

  if (simulationCount !== null)
    return (
      <>
        <DialogHeader>
          <DialogTitle ref={stepHeading} tabIndex={-1}>
            {t("sharepoint_fixture_simulation_complete_title")}
          </DialogTitle>
          <DialogDescription>
            {t("sharepoint_fixture_simulation_complete_description", {
              count: String(simulationCount)
            })}
          </DialogDescription>
        </DialogHeader>
        {demoPicker}
        <DialogFooter>
          <AstryxButton label={t("close")} onClick={onClose} />
        </DialogFooter>
      </>
    );

  if (result) {
    const createdId = result.items.find(
      (item) => item.status === "created" && item.integration_knowledge_id
    )?.integration_knowledge_id;
    return (
      <>
        <DialogHeader className="flex-row items-center gap-3">
          <VendorIcon type="sharepoint" size={32} />
          <DialogTitle ref={stepHeading} tabIndex={-1}>
            {result.created_count > 0
              ? t("integration_import_complete_title")
              : t("sharepoint_batch_import_all_failed", { failed: String(result.failed_count) })}
          </DialogTitle>
        </DialogHeader>
        <section className="flex min-h-0 flex-col gap-3 overflow-y-auto">
          {result.created_count > 0 && (
            <p className="text-ax-text-secondary text-sm">
              {result.created_count === 1
                ? t("integration_import_complete_description_one")
                : t("integration_import_complete_description", { count: result.created_count })}
            </p>
          )}
          {result.failed_count > 0 && (
            <>
              <p className="text-sm">
                {result.failed_count === 1
                  ? t("integration_import_complete_failed_one")
                  : t("integration_import_complete_failed", { failed: result.failed_count })}
              </p>
              <ul className="max-h-[30dvh] overflow-y-auto text-sm">
                {result.items
                  .filter((item) => item.status === "failed")
                  .map((item) => (
                    <li key={item.index} className="break-words">
                      {item.name}
                      {item.error ? `: ${item.error}` : ""}
                    </li>
                  ))}
              </ul>
            </>
          )}
        </section>
        <DialogFooter>
          {createdId && (
            <AstryxButton
              label={t("integration_import_view_site")}
              href={sourceHref(routeId, { kind: "item", id: createdId })}
              onClick={onClose}
              variant="secondary"
            />
          )}
          {result.created_count === 0 && (
            <AstryxButton
              label={t("retry")}
              onClick={() => {
                rescueFocus(() => stepHeading.current);
                setResult(null);
              }}
              variant="secondary"
            />
          )}
          <AstryxButton label={t("close")} onClick={onClose} />
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <DialogHeader className="flex-row items-center gap-3">
        <VendorIcon type="sharepoint" size={32} />
        <div className="min-w-0 flex-1">
          <DialogTitle ref={stepHeading} tabIndex={-1}>
            {t(site ? "import_choose_content" : "import_choose_site")}
          </DialogTitle>
          {(site || onBack) && (
            <DialogDescription className="mt-1 wrap-anywhere">
              {site?.name ?? integration?.name}
            </DialogDescription>
          )}
        </div>
      </DialogHeader>

      {demoPicker}
      {!scenario && space.embedding_models.length === 0 && (
        <p
          id="sharepoint-no-models"
          tabIndex={-1}
          className="border-warning/30 bg-warning/10 text-warning rounded-md border px-3 py-2 text-sm"
        >
          <span className="font-semibold">{t("warning")}:</span> {t("warning_no_embedding_models")}
        </p>
      )}

      {!site ? (
        <div className="flex min-h-0 min-w-0 flex-col gap-3 [@media(max-height:24rem)]:shrink-0">
          <TextInput
            id="sharepoint-site-search"
            {...KEYBOARD.search}
            role="searchbox"
            label={t("import_search_by_name")}
            isLabelHidden
            placeholder={t("import_search_by_name")}
            startIcon={Search}
            hasClear
            width="100%"
            value={search}
            onChange={setSearch}
          />
          {hasPublicTeams && (
            <label className="text-muted-foreground flex items-center gap-2 px-1 text-sm">
              <Checkbox
                checked={showPublicTeams}
                onCheckedChange={(checked) => setShowPublicTeams(checked === true)}
              />
              {t("sharepoint_toggle_public_non_member_teams")}
            </label>
          )}
          <RefreshError queries={[preview]} />
          <div
            id="sharepoint-sites"
            role="group"
            aria-label={t("sharepoint_available_sources")}
            className="max-h-[50dvh] min-h-0 overflow-y-auto rounded-md border p-1"
          >
            {!scenario && userIntegrationId.length === 0 ? (
              <ImportPreviewError
                message={t("integration_preview_connection_missing")}
                settingsHref={settingsHref}
              />
            ) : blockingError(preview) ? (
              <ImportPreviewError
                error={preview.error}
                message={t("integration_preview_failed")}
                isRetrying={preview.isFetching}
                onRetry={() => void preview.refetch()}
                settingsHref={settingsHref}
              />
            ) : preview.isPending ? (
              <div
                role="status"
                className="text-muted-foreground flex items-center gap-2 px-2 py-3 text-sm"
              >
                <Spinner size="sm" aria-hidden /> {t("loading_available_sites")}
              </div>
            ) : groups.length === 0 ? (
              <p className="text-muted-foreground px-2 py-3 text-sm">
                {t("no_matching_sites_found")}
              </p>
            ) : (
              groups.map((group) => (
                <div key={group.category}>
                  <div className="text-muted-foreground px-2 pt-2 pb-1 text-xs font-medium tracking-wide uppercase">
                    {categoryLabel(group.category, t)}
                  </div>
                  {group.items.map((entry) => (
                    <button
                      key={entry.key}
                      type="button"
                      className="hover:bg-muted focus-visible:outline-ring flex min-h-11 w-full items-center gap-3 rounded-md px-2 py-2 text-start focus-visible:outline-2 focus-visible:-outline-offset-2"
                      onClick={() => chooseSite(entry)}
                    >
                      {entry.type === "onedrive" ? (
                        <Cloud className="text-muted-foreground size-4 shrink-0" />
                      ) : (
                        <Globe className="text-muted-foreground size-4 shrink-0" />
                      )}
                      <span className="min-w-0 flex-1 text-sm wrap-anywhere">{entry.name}</span>
                      <ChevronRight
                        aria-hidden="true"
                        className="text-muted-foreground size-4 shrink-0"
                      />
                    </button>
                  ))}
                </div>
              ))
            )}
          </div>
        </div>
      ) : (
        <div className="flex max-h-[60dvh] min-h-0 min-w-0 flex-col gap-3 overflow-y-auto px-1 py-1 [@media(max-height:24rem)]:shrink-0">
          <div
            id="sharepoint-tree"
            role="group"
            tabIndex={-1}
            aria-label={t("sharepoint_step_content")}
            {...fieldProblemProps("sharepoint-tree", visibleItemsProblem)}
          >
            <SharePointFolderTree
              userIntegrationId={userIntegrationId}
              scenario={scenario}
              spaceId={space.id}
              site={{ key: site.key, name: site.name, type: site.type }}
              selectedKeys={selectedKeys}
              selectedPaths={selected
                .filter((entry) => entry.item.type !== "file")
                .map((entry) => entry.item.path)}
              onToggleSelect={toggleSelect}
              onSelectMany={(items) => {
                setSubmitted(false);
                setSelected((current) => selectImportItems(current, items));
              }}
              onDeselectMany={(items) => {
                setSubmitted(false);
                const keys = new Set(items.map(buildSelectionKey));
                setSelected((current) => current.filter((entry) => !keys.has(entry.selectionKey)));
              }}
            />
          </div>
          <FieldProblem id="sharepoint-tree" problem={visibleItemsProblem} />

          {selected.length > 0 && (
            <>
              <div className="bg-accent rounded-md border px-3 py-2">
                <div className="text-sm font-medium">
                  {t("sharepoint_import_selection_count", {
                    count: selected.length,
                    limit: MAX_SHAREPOINT_IMPORT_ITEMS
                  })}
                </div>
              </div>

              {requiresWrapperName && (
                <div className="flex flex-col gap-1">
                  <Label htmlFor="sharepoint-wrapper-name">
                    {t("sharepoint_wrapper_name_label")} <span className="text-destructive">*</span>
                  </Label>
                  <p id="sharepoint-wrapper-name-hint" className="text-muted-foreground text-xs">
                    {t("sharepoint_wrapper_name_required_hint")}
                  </p>
                  <Input
                    id="sharepoint-wrapper-name"
                    value={wrapperName}
                    maxLength={KNOWLEDGE_NAME_MAX_LENGTH}
                    placeholder={t("sharepoint_wrapper_name_placeholder")}
                    onChange={(event) => setWrapperName(event.target.value)}
                    {...fieldProblemProps(
                      "sharepoint-wrapper-name",
                      shown(wrapperNameProblem),
                      "sharepoint-wrapper-name-hint"
                    )}
                  />
                  <FieldProblem id="sharepoint-wrapper-name" problem={shown(wrapperNameProblem)} />
                </div>
              )}

              <div className="max-h-48 overflow-y-auto rounded-md border">
                {selected.map((entry) => (
                  <div key={entry.selectionKey} className="border-b px-3 py-2 last:border-b-0">
                    <div className="flex items-center gap-2">
                      <Input
                        className="h-8 min-w-0 flex-1 text-sm"
                        aria-label={t("sharepoint_import_name_for", { name: entry.item.name })}
                        value={entry.importName}
                        maxLength={KNOWLEDGE_NAME_MAX_LENGTH}
                        onChange={(event) =>
                          updateImportName(entry.selectionKey, event.target.value)
                        }
                      />
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={t("sharepoint_remove_item", { name: entry.item.name })}
                        onClick={() => toggleSelect(entry.item)}
                      >
                        {t("remove")}
                      </Button>
                    </div>
                    <div className="text-muted-foreground mt-1 flex min-w-0 items-center gap-2 text-xs">
                      <span className="min-w-0 flex-1 truncate">{entry.item.path}</span>
                      {entry.item.size != null && (
                        <span className="shrink-0">({formatBytes(entry.item.size, locale)})</span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
          {!scenario && (
            <EmbeddingModelSelect
              models={space.embedding_models}
              value={embeddingModelId}
              onChange={setEmbeddingModelId}
            />
          )}
        </div>
      )}

      <DialogFooter className="shrink-0">
        {scenario && !site && (
          <AstryxButton label={t("sharepoint_demo_open_source")} href={demoSourceHref(routeId)} />
        )}
        <Button variant="outline" onClick={site ? () => chooseSite(null) : (onBack ?? onClose)}>
          {t(site || onBack ? "back" : "cancel")}
        </Button>
        {/* Never disabled: busy, it keeps focus and a second press is ignored. */}
        {site && (
          <Button aria-busy={pending || undefined} onClick={submit}>
            {t(scenario ? "sharepoint_fixture_simulate_import" : pending ? "importing" : "import")}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}
