import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@/components/astryx/text-input";
import { Token } from "@astryxdesign/core/Token";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Lock, Plus, RefreshCw, Search } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { LoadingState } from "@/components/composites/loading-state";
import {
  formatCostPerImage,
  formatCostPerMillionTokens,
  formatCostPerMinute,
  formatTokens
} from "@/features/ai-models/format-model-stats";
import { securityClassificationsQueryOptions } from "@/features/admin/security-classifications/security-classifications";
import { browserApi } from "@/lib/api/browser";
import { toastApiError } from "@/lib/api/toast";
import { matchesSearch } from "@/lib/search";
import { toast } from "@/lib/toast";
import {
  type CatalogModel,
  getModelDefaults,
  listProviderModels,
  NO_SUGGESTIONS_PROVIDERS,
  staticCatalogModels
} from "./model-catalog";
import { reasoningEffortLabel } from "@/features/chat/reasoning-effort";
import {
  namedReasoningLevels,
  NO_STORED_REASONING_LEVELS,
  ReasoningLevelList,
  reasoningLevelsPatch,
  type ReasoningLevel
} from "./reasoning-levels";
import {
  providerCapabilitiesQueryOptions,
  type RealtimeEligibility,
  realtimeRefusalKey
} from "./model-providers";
import { useModelTypeLabel } from "./model-type-label";
import {
  type AdminModel,
  adminModelsQueryOptions,
  createTenantModel,
  MODELS_KEY,
  type ModelKind,
  type ModelsPresentation,
  validateProviderModel
} from "./models";
import { useFieldFocus } from "./provider-form-fields";
import { KEYBOARD } from "@/components/astryx/keyboard-hints";

import {
  defaultModelHosting,
  EMBEDDING_FAMILIES,
  HOSTING_REGIONS,
  isEmbeddingFamily,
  isHostingRegion,
  type EmbeddingFamily,
  type HostingRegion
} from "./model-metadata-options";

const NO_CLASSIFICATION = "__none__";

/** Where the tenant's models of each type are listed. */
const MODEL_LISTS = {
  completion: "completion_models",
  embedding: "embedding_models",
  transcription: "transcription_models",
  image: "image_models",
  rerank: "rerank_models"
} as const satisfies Record<ModelKind, keyof ModelsPresentation>;

type ExistingModel = Pick<AdminModel, "name" | "nickname" | "provider_id" | "is_deprecated">;

/** A model the catalog knows nothing about. */
const NO_CAPABILITIES = {
  supports_vision: false,
  supports_function_calling: false,
  supports_reasoning: false
};

/** Vision, tools and reasoning in words, as the model table shows them. */
function capabilityLabels(t: ReturnType<typeof useTranslations>, model: CatalogModel): string[] {
  return [
    model.supports_vision ? t("admin_models_capability_vision") : null,
    model.supports_function_calling ? t("model_label_tool_calling") : null,
    model.supports_reasoning ? t("model_label_reasoning") : null
  ].filter((label): label is string => label !== null);
}

/** The catalog's indicative price in the unit the model type is priced in. */
function catalogPrice(
  t: ReturnType<typeof useTranslations>,
  model: CatalogModel,
  mode: ModelKind
): string | null {
  if (mode === "image") {
    const value = formatCostPerImage(model.cost_per_image);
    return value ? t("model_cost_chip_per_image", { value }) : null;
  }
  if (mode === "transcription") {
    const cost = formatCostPerMinute(model.cost_per_minute);
    return cost ? t("model_cost_per_minute", { cost }) : null;
  }
  const price = formatCostPerMillionTokens(model.input_cost_per_token);
  return price ? t("price_per_million", { price }) : null;
}

/** The display name a pick is created with. */
function createdName(model: CatalogModel): string {
  return model.display_name?.trim() || model.name;
}

/** A completion model needs both token limits before it can be created. */
function missingTokenLimits(model: CatalogModel, mode: ModelKind): boolean {
  return (
    mode === "completion" && (!(model.max_input_tokens ?? 0) || !(model.max_output_tokens ?? 0))
  );
}

/**
 * The wizard's model step: the provider's live model list (`/models`), else
 * the static LiteLLM catalog (never for a server of its own), to pick several
 * from, plus models added by id.
 * Picks the catalog knows no token limits for ask for them. All picks are
 * validated with the provider and created in one batch.
 *
 * `frame` puts the fields and the step's buttons into the wizard's dialog
 * layout, so the buttons stay in view while the list scrolls.
 */
export function ModelCatalogStep({
  providerId,
  providerType,
  hasOwnEndpoint,
  realtimeEligibility,
  mode = "completion",
  supportedModes,
  onModeChange,
  onCreated,
  onBusyChange,
  onBack,
  frame
}: {
  providerId: string;
  providerType: string;
  /** A server at an address of its own: only its list says what it has (`hasOwnEndpoint`). */
  hasOwnEndpoint: boolean;
  /** The provider's answer to whether it can carry live text. */
  realtimeEligibility: RealtimeEligibility | undefined;
  mode?: ModelKind;
  supportedModes?: ModelKind[];
  onModeChange?: (mode: ModelKind) => void;
  onCreated: (ids: string[]) => void;
  onBusyChange?: (busy: boolean) => void;
  onBack: () => void;
  frame: (content: React.ReactNode, footer: React.ReactNode) => React.ReactNode;
}) {
  const t = useTranslations();
  const typeLabel = useModelTypeLabel();
  const queryClient = useQueryClient();
  const announce = useAnnounce();
  const focus = useFieldFocus();
  const acknowledgeRef = useRef<HTMLInputElement>(null);
  const failuresId = useId();

  const capsQuery = useQuery(providerCapabilitiesQueryOptions(browserApi));
  const securityQuery = useQuery(securityClassificationsQueryOptions(browserApi));
  const liveQuery = useQuery({
    queryKey: ["provider-models", providerId, mode],
    queryFn: () => listProviderModels(browserApi, providerId, mode),
    staleTime: 60_000
  });

  const staticModels = useMemo(
    () => staticCatalogModels(capsQuery.data, providerType, mode),
    [capsQuery.data, providerType, mode]
  );
  // The provider's models of this type: picking one again would be refused
  // (a display name is unique per provider, 9017), so they are marked instead.
  const modelsQuery = useQuery(adminModelsQueryOptions(browserApi));
  const providerModels = useMemo(() => {
    const models: ExistingModel[] = modelsQuery.data?.[MODEL_LISTS[mode]] ?? [];
    return models.filter((model) => model.provider_id === providerId && !model.is_deprecated);
  }, [modelsQuery.data, mode, providerId]);
  /** The provider has this model already: the same id, or the name it would get. */
  const isAdded = useCallback(
    (model: CatalogModel) =>
      providerModels.some(
        (existing) =>
          existing.name === model.name ||
          existing.nickname?.toLowerCase() === createdName(model).toLowerCase()
      ),
    [providerModels]
  );

  const liveModels = liveQuery.data?.models ?? [];
  // The type's built-in models say nothing about a server of its own, so
  // they are never offered for one (they came with the type's prices).
  const catalog = liveModels.length > 0 || hasOwnEndpoint ? liveModels : staticModels;
  const usedFallback = liveModels.length === 0 && Boolean(liveQuery.data?.error);
  /** Why a server of its own offers nothing: one banner instead of the count. */
  const listNotice =
    hasOwnEndpoint && liveModels.length === 0
      ? liveQuery.data?.error
        ? {
            status: "warning" as const,
            title: t("provider_models_list_failed"),
            description: t("provider_models_list_failed_description")
          }
        : {
            status: "info" as const,
            title: t("provider_models_none_of_type", { type: typeLabel(mode) }),
            description: t("provider_models_none_of_type_description")
          }
      : null;
  const loading = liveQuery.isLoading || capsQuery.isLoading || modelsQuery.isLoading;

  const [selected, setSelected] = useState<Map<string, CatalogModel>>(new Map());
  /** What was known of each model added by id, before anything was typed in for it. */
  const [manualSources, setManualSources] = useState<Map<string, CatalogModel>>(new Map());
  /** The reasoning levels set by hand, for the models that have any. */
  const [ownLevels, setOwnLevels] = useState<Map<string, ReasoningLevel[]>>(new Map());
  const [search, setSearch] = useState("");
  const [manualName, setManualName] = useState("");
  const [manualBusy, setManualBusy] = useState(false);
  /** An id typed in that the provider has already. */
  const [manualTaken, setManualTaken] = useState<string | null>(null);
  const [chosenHosting, setChosenHosting] = useState<HostingRegion | null>(null);
  // The type says where its cloud service stands; it says nothing about a
  // server of its own, so that one has no default and must be chosen.
  const hosting = chosenHosting ?? (hasOwnEndpoint ? null : defaultModelHosting(providerType));
  const hostingRef = useRef<HTMLButtonElement>(null);
  const [embeddingFamily, setEmbeddingFamily] = useState<EmbeddingFamily>("openai");
  const [classificationId, setClassificationId] = useState(NO_CLASSIFICATION);
  /** The picked models marked for live text, by id. */
  const [liveNames, setLiveNames] = useState<Set<string>>(new Set());
  const realtimeAvailable = realtimeEligibility === "eligible";
  const realtimeRefusal = realtimeRefusalKey(realtimeEligibility);
  const realtimeReasonId = useId();
  const [validating, setValidating] = useState(false);
  const [createAnyway, setCreateAnyway] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [validationFailures, setValidationFailures] = useState<
    { model: string; message: string }[]
  >([]);

  const countText =
    listNotice?.title ??
    `${t("models_found_count", { count: catalog.length })}${
      usedFallback ? ` · ${t("provider_models_fallback_notice")}` : ""
    }`;
  // How many models the list offers, or the banner's title when it offers
  // none, once it has loaded (WCAG 4.1.3).
  const wasLoading = useRef(loading);
  useEffect(() => {
    if (wasLoading.current && !loading) announce(countText);
    wasLoading.current = loading;
  }, [loading, countText, announce]);

  // Picks added by id are not in the catalog; they head the list so they can
  // be seen and unticked like the others.
  const listed = useMemo(() => {
    const added = [...selected.values()].filter(
      (model) => !catalog.some((item) => item.name === model.name)
    );
    return [...added, ...catalog].filter((model) =>
      matchesSearch([model.name, model.display_name], search)
    );
  }, [catalog, search, selected]);

  function resetOutcome() {
    setValidationFailures([]);
    setCreateAnyway(false);
  }

  /** The list reports the ticked models it shows; picks it hides are kept. */
  function selectListed(names: string[]) {
    setSelected((previous) => {
      const shown = new Set(listed.map((model) => model.name));
      const next = new Map([...previous].filter(([name]) => !shown.has(name)));
      for (const name of names) {
        const model = previous.get(name) ?? listed.find((item) => item.name === name);
        if (model) next.set(name, model);
      }
      return next;
    });
    resetOutcome();
  }

  function setTokenLimit(
    name: string,
    key: "max_input_tokens" | "max_output_tokens",
    value: number
  ) {
    setSelected((previous) => {
      const model = previous.get(name);
      if (!model) return previous;
      return new Map(previous).set(name, { ...model, [key]: value });
    });
    resetOutcome();
  }

  function setReasoning(name: string, on: boolean) {
    setSelected((previous) => {
      const model = previous.get(name);
      if (!model) return previous;
      return new Map(previous).set(name, { ...model, supports_reasoning: on });
    });
  }

  /** What Eneo gives the model when its levels are not set by hand. */
  function levelsLeftToEneo(model: CatalogModel) {
    const known = namedReasoningLevels(model.reasoning_effort_options);
    return known.length > 0
      ? t("model_reasoning_levels_auto_now", {
          levels: known.map((level) => reasoningEffortLabel(level, t)).join(", ")
        })
      : t("model_reasoning_levels_auto");
  }

  /** `null` leaves the model's levels to Eneo. */
  function setOwnLevelsFor(name: string, levels: ReasoningLevel[] | null) {
    setOwnLevels((previous) => {
      const next = new Map(previous);
      if (levels) next.set(name, levels);
      else next.delete(name);
      return next;
    });
  }

  async function addManual() {
    const name = manualName.trim();
    if (!name || manualBusy) return;
    let model = selected.get(name) ?? catalog.find((item) => item.name === name);
    // Said at the field, which keeps focus.
    if (isAdded(model ?? { ...NO_CAPABILITIES, name })) {
      setManualTaken(name);
      return;
    }
    if (!model) {
      setManualBusy(true);
      const defaults = await getModelDefaults(browserApi, name, providerType);
      setManualBusy(false);
      const source = { ...(defaults ?? NO_CAPABILITIES), name };
      model = source;
      setManualSources((previous) => new Map(previous).set(name, source));
    }
    const next = new Map(selected).set(name, model);
    setSelected(next);
    setManualName("");
    // Focus stays in the field; the list shows the pick at the top.
    announce(t("models_selected_count", { count: next.size }));
    resetOutcome();
  }

  const selectedModels = useMemo(() => [...selected.values()], [selected]);
  const onlyPick = selectedModels.length === 1 ? selectedModels[0] : undefined;
  const needsLimits = selectedModels.filter((model) => missingTokenLimits(model, mode));
  // Judged by what was known when the model was picked: the limits typed in must
  // not take its fields away.
  const lackedLimits = (model: CatalogModel) =>
    missingTokenLimits(
      manualSources.get(model.name) ?? catalog.find((item) => item.name === model.name) ?? model,
      mode
    );
  // A model that reasons has levels to set, whatever else is known of it.
  const ownDetailModels = selectedModels.filter(
    (model) => lackedLimits(model) || (mode === "completion" && model.supports_reasoning)
  );
  const selectedClassification =
    classificationId === NO_CLASSIFICATION ? null : { id: classificationId };

  async function validateSelectedModels(models: CatalogModel[]) {
    const results = await Promise.all(
      models.map(async (model) => {
        const result = (await validateProviderModel(browserApi, providerId, {
          model_name: model.name,
          model_type: mode
        })) as Record<string, unknown>;
        if (result.success === true) return null;
        return {
          model: model.display_name ?? model.name,
          message:
            typeof result.error === "string"
              ? result.error
              : typeof result.message === "string"
                ? result.message
                : t("model_validation_failed")
        };
      })
    );
    return results.filter((result): result is { model: string; message: string } =>
      Boolean(result)
    );
  }

  const create = useMutation({
    mutationFn: async (region: HostingRegion) => {
      const models = selectedModels;
      const results = await Promise.allSettled(
        models.map((model) => {
          const displayName = createdName(model);
          if (mode === "embedding") {
            return createTenantModel(browserApi, "embedding", {
              provider_id: providerId,
              name: model.name,
              display_name: displayName,
              family: embeddingFamily,
              dimensions: model.output_vector_size ?? null,
              max_input: model.max_input_tokens ?? null,
              hosting: region,
              input_cost_per_token: model.input_cost_per_token ?? null,
              output_cost_per_token: model.output_cost_per_token ?? null,
              security_classification: selectedClassification
            });
          }
          if (mode === "image") {
            return createTenantModel(browserApi, "image", {
              provider_id: providerId,
              name: model.name,
              display_name: displayName,
              family: providerType,
              hosting: region,
              cost_per_image: model.cost_per_image ?? null,
              // The request defaults are edited afterwards; "auto" lets the model decide.
              default_size: "auto",
              default_quality: "auto",
              security_classification: selectedClassification
            });
          }
          if (mode === "rerank") {
            // Candidate factor and cap keep the backend's defaults until edited.
            return createTenantModel(browserApi, "rerank", {
              provider_id: providerId,
              name: model.name,
              display_name: displayName,
              family: providerType,
              hosting: region,
              security_classification: selectedClassification
            });
          }
          if (mode === "transcription") {
            return createTenantModel(browserApi, "transcription", {
              provider_id: providerId,
              name: model.name,
              display_name: displayName,
              family: providerType,
              hosting: region,
              cost_per_minute: model.cost_per_minute ?? null,
              supports_realtime: liveNames.has(model.name) && realtimeAvailable,
              security_classification: selectedClassification
            });
          }
          return createTenantModel(browserApi, "completion", {
            provider_id: providerId,
            name: model.name,
            display_name: displayName,
            max_input_tokens: model.max_input_tokens ?? 0,
            max_output_tokens: model.max_output_tokens ?? 0,
            vision: model.supports_vision,
            reasoning: model.supports_reasoning,
            ...reasoningLevelsPatch({
              reasoning: model.supports_reasoning,
              own: ownLevels.has(model.name),
              levels: ownLevels.get(model.name) ?? [],
              stored: NO_STORED_REASONING_LEVELS
            }),
            supports_tool_calling: model.supports_function_calling,
            hosting: region,
            family: providerType,
            input_cost_per_token: model.input_cost_per_token ?? null,
            output_cost_per_token: model.output_cost_per_token ?? null,
            security_classification: selectedClassification
          });
        })
      );
      const failures = results.filter((result) => result.status === "rejected");
      // All failed: surface the real error (e.g. "model already exists") and
      // keep the dialog open by throwing so onError runs.
      if (models.length > 0 && failures.length === models.length) {
        throw (failures[0] as PromiseRejectedResult).reason;
      }
      return {
        total: models.length,
        failed: failures.length,
        ids: results.flatMap((result) => (result.status === "fulfilled" ? [result.value.id] : []))
      };
    },
    onSuccess: ({ total, failed, ids }) => {
      void queryClient.invalidateQueries({ queryKey: MODELS_KEY });
      resetOutcome();
      if (failed === 0) toast.success(t("models_added_count", { count: total }));
      else toast.warning(t("models_added_partial", { added: total - failed, total }));
      onCreated(ids);
    },
    onError: (error) => toastApiError(error, t)
  });

  const busy = create.isPending || validating;
  // Closing during validation can still lead to a write; release the parent's
  // close guard when this step leaves, including after a failed operation.
  useLayoutEffect(() => {
    onBusyChange?.(busy);
  }, [busy, onBusyChange]);
  useLayoutEffect(
    () => () => {
      onBusyChange?.(false);
    },
    [onBusyChange]
  );
  const canList = !NO_SUGGESTIONS_PROVIDERS.has(providerType);
  const modes = supportedModes?.length ? supportedModes : [mode];

  /** Moves focus to the first problem, shown at its field (WCAG 3.3.1). */
  function focusFirstProblem(): boolean {
    if (!hosting) {
      hostingRef.current?.focus();
      return Boolean(hostingRef.current);
    }
    if (selected.size === 0) return focus.focus("list") || focus.focus("manual");
    const model = needsLimits[0];
    if (!model) return false;
    return focus.focus(
      `${model.name}:${model.max_input_tokens ? "max_output_tokens" : "max_input_tokens"}`
    );
  }

  async function handleCreate() {
    if (busy) return;
    if (!hosting || selected.size === 0 || needsLimits.length > 0) {
      flushSync(() => setSubmitted(true));
      focusFirstProblem();
      return;
    }
    if (validationFailures.length > 0 && !createAnyway) {
      acknowledgeRef.current?.focus();
      return;
    }
    if (!createAnyway) {
      setValidating(true);
      try {
        const failures = await validateSelectedModels(selectedModels);
        if (failures.length > 0) {
          flushSync(() => {
            setValidationFailures(failures);
            setValidating(false);
          });
          // The next decision: create anyway, or change the picks.
          acknowledgeRef.current?.focus();
          return;
        }
      } catch (error) {
        setValidating(false);
        toastApiError(error, t);
        return;
      }
      setValidating(false);
    }
    create.mutate(hosting);
  }

  const noSelection = submitted && selected.size === 0;

  const content = (
    <div className="flex flex-col gap-5">
      {modes.length > 1 && onModeChange && (
        <Selector
          label={t("model_type")}
          options={modes.map((value) => ({ value, label: typeLabel(value) }))}
          value={mode}
          onChange={(value) => {
            onModeChange(value as ModelKind);
            setSelected(new Map());
            setLiveNames(new Set());
            setSubmitted(false);
            resetOutcome();
          }}
        />
      )}

      <Selector
        ref={hostingRef}
        label={t("hosting_region")}
        description={hasOwnEndpoint ? t("hosting_region_own_server_help") : undefined}
        placeholder={t("hosting_region_placeholder")}
        options={HOSTING_REGIONS.map((value) => ({ value, label: t(`hosting_${value}`) }))}
        value={hosting ?? undefined}
        isRequired={hasOwnEndpoint}
        status={
          submitted && !hosting
            ? { type: "error", message: t("form_problem_choose_hosting_region") }
            : undefined
        }
        onChange={(value) => {
          if (isHostingRegion(value)) setChosenHosting(value);
        }}
      />
      {mode === "embedding" && (
        <Selector
          label={t("model_family")}
          description={t("model_family_help")}
          options={EMBEDDING_FAMILIES.map((value) => ({
            value,
            label: t(`model_family_${value}`)
          }))}
          value={embeddingFamily}
          onChange={(value) => {
            if (isEmbeddingFamily(value)) setEmbeddingFamily(value);
          }}
        />
      )}

      {securityQuery.data?.security_enabled && (
        <Selector
          label={t("security_classification")}
          options={[
            { value: NO_CLASSIFICATION, label: t("none") },
            ...securityQuery.data.security_classifications.map((classification) => ({
              value: classification.id,
              label: classification.name
            }))
          ]}
          value={classificationId}
          onChange={setClassificationId}
        />
      )}

      {canList && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-48 flex-1">
              <TextInput
                label={t("filter_catalog")}
                isLabelHidden
                placeholder={t("filter_catalog")}
                startIcon={Search}
                {...KEYBOARD.search}
                value={search}
                onChange={setSearch}
                hasClear
              />
            </div>
            <Button
              label={t("provider_form_refetch_models")}
              icon={<RefreshCw className="size-4" aria-hidden="true" />}
              // Keeps focus while the list reloads; a second press is ignored.
              isLoading={liveQuery.isFetching}
              isInterruptible
              onClick={() => {
                if (!liveQuery.isFetching) void liveQuery.refetch();
              }}
            >
              {t("refetch")}
            </Button>
          </div>
          {loading ? (
            <LoadingState rows={3} label={t("loading")} />
          ) : (
            <>
              {listNotice ? (
                <Banner
                  status={listNotice.status}
                  title={listNotice.title}
                  description={listNotice.description}
                />
              ) : (
                <Text type="supporting">{countText}</Text>
              )}
              {listed.length === 0 ? (
                listNotice ? null : (
                  <Text type="supporting">{t("no_models_found")}</Text>
                )
              ) : (
                <CheckboxList
                  ref={focus.ref("list")}
                  label={t("provider_form_catalog_label")}
                  isLabelHidden
                  value={listed.map((model) => model.name).filter((name) => selected.has(name))}
                  onChange={selectListed}
                  density="compact"
                  hasDividers
                  // The options scroll in their own box (focus scrolls them from
                  // the keyboard); the error below stays in view.
                  containerClassName="[&_[role=group]]:border-ax-border [&_[role=group]]:rounded-ax-element [&_[role=group]]:max-h-72 [&_[role=group]]:overflow-y-auto [&_[role=group]]:border [&_[role=group]]:px-3 [&_[role=group]]:py-1"
                  status={
                    noSelection
                      ? { type: "error", message: t("provider_form_select_model_required") }
                      : undefined
                  }
                >
                  {listed.map((model) => {
                    const added = isAdded(model);
                    const price = catalogPrice(t, model, mode);
                    const capabilities = capabilityLabels(t, model);
                    const details = [
                      // In words, not only as the dimmed checkbox (WCAG 1.4.1).
                      added ? t("provider_form_model_added") : null,
                      model.display_name && model.display_name !== model.name ? model.name : null,
                      model.max_input_tokens ? formatTokens(model.max_input_tokens) : null,
                      price
                    ].filter(Boolean);
                    return (
                      <CheckboxListItem
                        key={model.name}
                        value={model.name}
                        label={model.display_name ?? model.name}
                        isDisabled={added}
                        // Below the name, not beside it: on a phone the name
                        // would be cut off.
                        description={
                          details.length > 0 || capabilities.length > 0 ? (
                            <span className="flex flex-col gap-1">
                              {details.length > 0 ? <span>{details.join(" · ")}</span> : null}
                              {capabilities.length > 0 ? (
                                <span className="flex flex-wrap gap-1">
                                  {capabilities.map((label) => (
                                    <Token key={label} label={label} size="sm" />
                                  ))}
                                </span>
                              ) : null}
                            </span>
                          ) : undefined
                        }
                      />
                    );
                  })}
                </CheckboxList>
              )}
            </>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-48 flex-1">
          <TextInput
            ref={focus.ref("manual")}
            label={canList ? t("model_not_listed") : t("enter_model_id")}
            placeholder={t("model_identifier")}
            value={manualName}
            onChange={(value) => {
              setManualName(value);
              setManualTaken(null);
            }}
            onEnter={() => void addManual()}
            autoComplete="off"
            status={
              manualTaken
                ? {
                    type: "error",
                    message: t("provider_form_model_added_error", { name: manualTaken })
                  }
                : noSelection && (!canList || listed.length === 0)
                  ? { type: "error", message: t("provider_form_select_model_required") }
                  : undefined
            }
          />
        </div>
        <Button
          label={t("provider_form_add_model_id")}
          icon={<Plus className="size-4" aria-hidden="true" />}
          isLoading={manualBusy}
          isInterruptible
          onClick={() => void addManual()}
        >
          {t("add")}
        </Button>
      </div>

      {/* Live text is marked per picked model, below the list they are picked
          in: a model for audio files must not get it because a live model
          was picked with it. Nothing to mark before a model is picked. */}
      {mode === "transcription" &&
        selected.size > 0 &&
        (selected.size > 1 && realtimeAvailable ? (
          <CheckboxList
            label={t("live_transcription_support")}
            description={t("live_text_per_model_help")}
            value={selectedModels.map((model) => model.name).filter((name) => liveNames.has(name))}
            onChange={(names) => setLiveNames(new Set(names))}
            density="compact"
          >
            {selectedModels.map((model) => (
              <CheckboxListItem
                key={model.name}
                value={model.name}
                label={model.display_name ?? model.name}
              />
            ))}
          </CheckboxList>
        ) : (
          <div className="flex flex-col gap-1">
            {/* The reason is a line of its own under the help, so it reads as
                why the box is locked rather than as more help; Astryx adds the
                reason's id to its own description. Locked, it is one box
                however many models are picked. */}
            <CheckboxInput
              label={t("live_transcription_support")}
              description={t("live_transcription_help")}
              aria-describedby={realtimeRefusal ? realtimeReasonId : undefined}
              value={realtimeAvailable && Boolean(onlyPick && liveNames.has(onlyPick.name))}
              onChange={(value) => {
                if (!onlyPick) return;
                const next = new Set(liveNames);
                if (value) next.add(onlyPick.name);
                else next.delete(onlyPick.name);
                setLiveNames(next);
              }}
              isDisabled={!realtimeAvailable}
            />
            {realtimeRefusal && (
              <p id={realtimeReasonId} className="flex items-start gap-1.5 pl-8">
                <Lock
                  aria-hidden="true"
                  className="text-ax-text-secondary mt-0.5 size-3.5 shrink-0"
                />
                <Text type="supporting">{t(realtimeRefusal)}</Text>
              </p>
            )}
          </div>
        ))}

      {ownDetailModels.map((model) => (
        <fieldset key={model.name} className="flex min-w-0 flex-col gap-3">
          <legend className="text-ax-text mb-1 text-sm font-semibold">
            {model.display_name ?? model.name}
          </legend>
          {lackedLimits(model) && (
            <>
              <Text type="supporting">{t("provider_form_token_limits_description")}</Text>
              <div className="grid gap-3 sm:grid-cols-2">
                {(["max_input_tokens", "max_output_tokens"] as const).map((key) => (
                  <NumberInput
                    key={key}
                    ref={focus.ref(`${model.name}:${key}`)}
                    label={t(key)}
                    value={model[key] ?? null}
                    onChange={(value) => setTokenLimit(model.name, key, value)}
                    isRequired
                    isIntegerOnly
                    min={1}
                    status={
                      submitted && !(model[key] ?? 0)
                        ? { type: "error", message: t("provider_form_token_limit_required") }
                        : undefined
                    }
                  />
                ))}
              </div>
              <CheckboxInput
                label={t("model_reasoning_can")}
                value={model.supports_reasoning}
                onChange={(on) => setReasoning(model.name, on)}
              />
            </>
          )}
          {model.supports_reasoning && (
            <>
              <CheckboxInput
                label={t("model_reasoning_levels_own")}
                description={ownLevels.has(model.name) ? undefined : levelsLeftToEneo(model)}
                value={ownLevels.has(model.name)}
                // Ticked from the start with the levels the registry lists for
                // the model, and none for a model it lists none of.
                onChange={(on) =>
                  setOwnLevelsFor(
                    model.name,
                    on ? namedReasoningLevels(model.reasoning_effort_options) : null
                  )
                }
              />
              {ownLevels.has(model.name) && (
                <ReasoningLevelList
                  value={ownLevels.get(model.name) ?? []}
                  onChange={(levels) => setOwnLevelsFor(model.name, levels)}
                />
              )}
            </>
          )}
        </fieldset>
      ))}

      {selected.size > 0 && (
        <Text type="supporting">{t("models_selected_count", { count: selected.size })}</Text>
      )}

      {validationFailures.length > 0 && (
        <div className="flex flex-col gap-3">
          {/* Mounted by the press on the create button: announced as an alert. A Banner's
              own role="alert" covers its title and description only, so the alert is around
              the banner: which models failed, and why, is its content. The checkbox that takes
              focus is described by the failures too. */}
          <div role="alert">
            <Banner
              status="warning"
              title={t("model_validation_warning_title")}
              collapsible={false}
            >
              <ul id={failuresId} className="flex flex-col gap-1.5">
                {validationFailures.map((failure) => (
                  <li key={failure.model} className="flex flex-wrap items-center gap-2 text-sm">
                    <Token label={failure.model} size="sm" />
                    <span className="text-ax-text-secondary">{failure.message}</span>
                  </li>
                ))}
              </ul>
            </Banner>
          </div>
          <CheckboxInput
            ref={acknowledgeRef}
            label={t("model_validation_create_anyway_ack")}
            aria-describedby={failuresId}
            value={createAnyway}
            onChange={setCreateAnyway}
          />
        </div>
      )}
    </div>
  );

  const footer = (
    <div className="flex flex-wrap justify-end gap-2">
      <Button label={t("back")} isDisabled={busy} onClick={onBack} />
      <Button
        variant="primary"
        label={
          validationFailures.length > 0
            ? t("create_anyway")
            : t("add_n_models", { count: selected.size })
        }
        // Keeps focus while models are validated and created.
        isLoading={busy}
        isInterruptible
        onClick={() => void handleCreate()}
      />
    </div>
  );

  return frame(content, footer);
}
