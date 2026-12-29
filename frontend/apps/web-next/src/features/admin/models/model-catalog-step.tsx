import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { NumberInput } from "@/components/astryx/number-input";
import { TextInput } from "@/components/astryx/text-input";
import { Token } from "@astryxdesign/core/Token";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, RefreshCw, Search } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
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
import { providerCapabilitiesQueryOptions } from "./model-providers";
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
  type EmbeddingFamily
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

const TOKEN_LIMITS = ["max_input_tokens", "max_output_tokens"] as const;
type TokenLimit = (typeof TOKEN_LIMITS)[number];

/** A completion model needs both token limits before it can be created. */
function missingTokenLimits(model: CatalogModel, mode: ModelKind): TokenLimit[] {
  return mode === "completion" ? TOKEN_LIMITS.filter((limit) => !(model[limit] ?? 0)) : [];
}

const limitField = (model: CatalogModel, limit: TokenLimit) => `${model.name}:${limit}`;

/**
 * `asksLimits` is decided when the model is picked: neither the limits typed in
 * nor a list that is loaded again may take the fields for them away.
 */
type PickedModel = CatalogModel & { asksLimits: boolean };

const pick = (model: CatalogModel, mode: ModelKind): PickedModel => ({
  ...model,
  asksLimits: missingTokenLimits(model, mode).length > 0
});

/**
 * The wizard's model step: the provider's live model list (`/models`), else
 * the static LiteLLM catalog, to pick several from, plus models added by id.
 * Picks the catalog knows no token limits for ask for them. All picks are
 * validated with the provider and created in one batch.
 *
 * `frame` puts the fields and the step's buttons into the wizard's dialog
 * layout, so the buttons stay in view while the list scrolls.
 */
export function ModelCatalogStep({
  providerId,
  providerType,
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
  const catalog = liveModels.length > 0 ? liveModels : staticModels;
  const usedFallback = liveModels.length === 0 && Boolean(liveQuery.data?.error);
  const loading = liveQuery.isLoading || capsQuery.isLoading || modelsQuery.isLoading;

  const [selected, setSelected] = useState<Map<string, PickedModel>>(new Map());
  /** The picks as they are once a lookup is done: more can be ticked while it runs. */
  const latestSelected = useRef(selected);
  useLayoutEffect(() => {
    latestSelected.current = selected;
  }, [selected]);
  /** The reasoning levels set by hand, for the models that have any. */
  const [ownLevels, setOwnLevels] = useState<Map<string, ReasoningLevel[]>>(new Map());
  const [search, setSearch] = useState("");
  const [manualName, setManualName] = useState("");
  const [manualBusy, setManualBusy] = useState(false);
  /** Counts the lookups by id: only the answer to the latest one is used. */
  const lookup = useRef(0);
  /** An id typed in that the provider has already. */
  const [manualTaken, setManualTaken] = useState<string | null>(null);
  const [hosting, setHosting] = useState(() => defaultModelHosting(providerType));
  const [embeddingFamily, setEmbeddingFamily] = useState<EmbeddingFamily>("openai");
  const [classificationId, setClassificationId] = useState(NO_CLASSIFICATION);
  const [validating, setValidating] = useState(false);
  const [createAnyway, setCreateAnyway] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  /** The limit fields that hold text they reject; the model keeps its last limit. */
  const [rejectedLimits, setRejectedLimits] = useState<ReadonlySet<string>>(new Set());
  const [validationFailures, setValidationFailures] = useState<
    { model: string; message: string }[]
  >([]);

  const countText = `${t("models_found_count", { count: catalog.length })}${
    usedFallback ? ` · ${t("provider_models_fallback_notice")}` : ""
  }`;
  // How many models the list offers, once it has loaded (WCAG 4.1.3).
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
        const model = listed.find((item) => item.name === name);
        if (model) next.set(name, previous.get(name) ?? pick(model, mode));
      }
      return next;
    });
    resetOutcome();
  }

  function markRejected(field: string, rejected: boolean) {
    setRejectedLimits((previous) => {
      if (previous.has(field) === rejected) return previous;
      const next = new Set(previous);
      if (rejected) next.add(field);
      else next.delete(field);
      return next;
    });
  }

  function setTokenLimit(name: string, key: TokenLimit, value: number) {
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
      const turn = ++lookup.current;
      setManualBusy(true);
      const defaults = await getModelDefaults(browserApi, name, providerType);
      if (turn !== lookup.current) return;
      setManualBusy(false);
      model = { ...(defaults ?? NO_CAPABILITIES), name };
    }
    const next = new Map(latestSelected.current);
    if (!next.has(name)) next.set(name, pick(model, mode));
    setSelected(next);
    // The next id can be on its way in already.
    setManualName((current) => (current.trim() === name ? "" : current));
    // Focus stays in the field; the list shows the pick at the top.
    announce(t("models_selected_count", { count: next.size }));
    resetOutcome();
  }

  const selectedModels = useMemo(() => [...selected.values()], [selected]);
  // What only a completion model has, also when the type was not known yet at the pick.
  const completionModels = mode === "completion" ? selectedModels : [];
  /** The fields of the limits to put right, in the order they stand. */
  const limitProblems = completionModels.flatMap((model) => {
    const missing = missingTokenLimits(model, mode);
    return TOKEN_LIMITS.filter(
      (limit) => missing.includes(limit) || rejectedLimits.has(limitField(model, limit))
    ).map((limit) => limitField(model, limit));
  });
  // A model that reasons has levels to set, whatever else is known of it.
  const ownDetailModels = completionModels.filter(
    (model) => model.asksLimits || model.supports_reasoning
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
    mutationFn: async (models: CatalogModel[]) => {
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
              hosting,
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
              hosting,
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
              hosting,
              security_classification: selectedClassification
            });
          }
          if (mode === "transcription") {
            return createTenantModel(browserApi, "transcription", {
              provider_id: providerId,
              name: model.name,
              display_name: displayName,
              family: providerType,
              hosting,
              cost_per_minute: model.cost_per_minute ?? null,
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
            hosting,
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

  // What the provider checks is what is created, so nothing can change until both are done.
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
    if (selected.size === 0) return focus.focus("list") || focus.focus("manual");
    return limitProblems[0] !== undefined && focus.focus(limitProblems[0]);
  }

  async function handleCreate() {
    // A model that is being looked up is not among the picks yet.
    if (busy || manualBusy) return;
    if (selected.size === 0 || limitProblems.length > 0) {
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
    create.mutate(selectedModels);
  }

  const noSelection = submitted && selected.size === 0;

  const content = (
    // Each field is told as well: to look locked, and since a Selector still
    // takes clicks around its disabled button.
    <fieldset disabled={busy} className="flex min-w-0 flex-col gap-5">
      {modes.length > 1 && onModeChange && (
        <Selector
          label={t("model_type")}
          isDisabled={busy}
          options={modes.map((value) => ({ value, label: typeLabel(value) }))}
          value={mode}
          onChange={(value) => {
            onModeChange(value as ModelKind);
            // The picks were of the other type, also one that is still looked up.
            lookup.current += 1;
            setManualBusy(false);
            setSelected(new Map());
            setSubmitted(false);
            resetOutcome();
          }}
        />
      )}

      <Selector
        label={t("hosting_region")}
        isDisabled={busy}
        options={HOSTING_REGIONS.map((value) => ({ value, label: t(`hosting_${value}`) }))}
        value={hosting}
        onChange={(value) => {
          if (isHostingRegion(value)) setHosting(value);
        }}
      />
      {mode === "embedding" && (
        <Selector
          label={t("model_family")}
          isDisabled={busy}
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
          isDisabled={busy}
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
                isDisabled={busy}
                value={search}
                onChange={setSearch}
                hasClear
              />
            </div>
            <Button
              label={t("provider_form_refetch_models")}
              icon={<RefreshCw className="size-4" aria-hidden="true" />}
              // eslint-disable-next-line eneo/no-busy-disabled-button -- the create button has the focus meanwhile
              isDisabled={busy}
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
              <Text type="supporting">{countText}</Text>
              {listed.length === 0 ? (
                <Text type="supporting">{t("no_models_found")}</Text>
              ) : (
                <CheckboxList
                  ref={focus.ref("list")}
                  label={t("provider_form_catalog_label")}
                  isLabelHidden
                  isDisabled={busy}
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
            isDisabled={busy}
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
                : noSelection && !canList
                  ? { type: "error", message: t("provider_form_select_model_required") }
                  : undefined
            }
          />
        </div>
        <Button
          label={t("provider_form_add_model_id")}
          icon={<Plus className="size-4" aria-hidden="true" />}
          // eslint-disable-next-line eneo/no-busy-disabled-button -- the create button has the focus meanwhile
          isDisabled={busy}
          isLoading={manualBusy}
          isInterruptible
          onClick={() => void addManual()}
        >
          {t("add")}
        </Button>
      </div>

      {ownDetailModels.map((model) => (
        <fieldset key={model.name} className="flex min-w-0 flex-col gap-3">
          <legend className="text-ax-text mb-1 text-sm font-semibold">
            {model.display_name ?? model.name}
          </legend>
          {model.asksLimits && (
            <>
              <Text type="supporting">{t("provider_form_token_limits_description")}</Text>
              <div className="grid gap-3 sm:grid-cols-2">
                {TOKEN_LIMITS.map((key) => (
                  <NumberInput
                    key={key}
                    ref={focus.ref(limitField(model, key))}
                    label={t(key)}
                    isDisabled={busy}
                    value={model[key] ?? null}
                    onEntryErrorChange={(error) =>
                      markRejected(limitField(model, key), error !== null)
                    }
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
                isDisabled={busy}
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
                isDisabled={busy}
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
                  isDisabled={busy}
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
              the banner: which models failed, and why, is its content. */}
          <div role="alert">
            <Banner
              status="warning"
              title={t("model_validation_warning_title")}
              collapsible={false}
            >
              <ul className="flex flex-col gap-1.5">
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
            isDisabled={busy}
            value={createAnyway}
            onChange={setCreateAnyway}
          />
        </div>
      )}
    </fieldset>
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
        isLoading={busy || manualBusy}
        isInterruptible
        onClick={() => void handleCreate()}
      />
    </div>
  );

  return frame(content, footer);
}
