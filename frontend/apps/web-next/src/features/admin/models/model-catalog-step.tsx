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
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { getErrorMessageForReason } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { matchesSearch } from "@/lib/search";
import { toast } from "@/lib/toast";
import {
  type CatalogBatch,
  createCatalogBatch,
  createdName,
  type CatalogModel,
  getModelDefaults,
  listProviderModels,
  NO_SUGGESTIONS_PROVIDERS,
  staticCatalogModels
} from "./model-catalog";
import { reasoningEffortLabel } from "@/features/chat/reasoning-effort";
import { namedReasoningLevels, ReasoningLevelList, type ReasoningLevel } from "./reasoning-levels";
import { providerCapabilitiesQueryOptions } from "./model-providers";
import { useModelTypeLabel } from "./model-type-label";
import {
  type AdminModel,
  adminModelsQueryOptions,
  modelAdminError,
  modelRegionAdvice,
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

type ProbeFailure = { model: string; message: string; blocked: boolean };
type Review = { batch: CatalogBatch; failures: ProbeFailure[] };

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

/** A completion model needs both token limits before it can be created. */
function missingTokenLimits(model: CatalogModel, mode: ModelKind): boolean {
  return (
    mode === "completion" && (!(model.max_input_tokens ?? 0) || !(model.max_output_tokens ?? 0))
  );
}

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
  const blockedRef = useRef<HTMLDivElement>(null);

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
  const listError = liveQuery.data?.error;
  const listProblem = listError
    ? (getErrorMessageForReason(listError, t) ?? t("provider_model_list_failed"))
    : null;
  const loading = liveQuery.isLoading || capsQuery.isLoading || modelsQuery.isLoading;

  const [selected, setSelected] = useState<Map<string, CatalogModel>>(new Map());
  /** What was known of each model added by id, before anything was typed in for it. */
  const [manualSources, setManualSources] = useState<Map<string, CatalogModel>>(new Map());
  /** The reasoning levels set by hand, for the models that have any. */
  const [ownLevels, setOwnLevels] = useState<Map<string, ReasoningLevel[]>>(new Map());
  const [search, setSearch] = useState("");
  const [manualName, setManualName] = useState("");
  const [lookup, setLookup] = useState<AbortController | null>(null);
  const manualBusy = lookup !== null;
  useLayoutEffect(() => () => lookup?.abort(), [lookup]);
  // A catalog pick can be made while defaults for a manual ID are in flight.
  const currentSelection = useRef(selected);
  useLayoutEffect(() => {
    currentSelection.current = selected;
  }, [selected]);
  /** An id typed in that the provider has already. */
  const [manualTaken, setManualTaken] = useState<string | null>(null);
  const [hosting, setHosting] = useState(() => defaultModelHosting(providerType));
  const [embeddingFamily, setEmbeddingFamily] = useState<EmbeddingFamily>("openai");
  const [classificationId, setClassificationId] = useState(NO_CLASSIFICATION);
  const [validation, setValidation] = useState<AbortController | null>(null);
  useLayoutEffect(() => () => validation?.abort(), [validation]);
  const [createAnyway, setCreateAnyway] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [review, setReview] = useState<Review | null>(null);
  const canOverride = review !== null && !review.failures.some((failure) => failure.blocked);
  const [discardFor, setDiscardFor] = useState<"back" | ModelKind | null>(null);

  const countText = [
    t("models_found_count", { count: catalog.length }),
    listProblem,
    listProblem && staticModels.length > 0 ? t("provider_models_fallback_notice") : null
  ]
    .filter(Boolean)
    .join(" · ");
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
    setReview(null);
    setCreateAnyway(false);
  }

  // Keep the selector, hosting and classification mounted. Reset the old
  // selection even when refreshed capabilities change the effective kind.
  const [selectionKind, setSelectionKind] = useState(mode);
  if (selectionKind !== mode) {
    setSelectionKind(mode);
    setValidation(null);
    setLookup(null);
    setSelected(new Map());
    setOwnLevels(new Map());
    setManualSources(new Map());
    setManualName("");
    setManualTaken(null);
    setSearch("");
    setSubmitted(false);
    setDiscardFor(null);
    resetOutcome();
  }

  /** The list reports the ticked models it shows; picks it hides are kept. */
  function selectListed(names: string[]) {
    if (busy) return;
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
    resetOutcome();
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
    resetOutcome();
    setOwnLevels((previous) => {
      const next = new Map(previous);
      if (levels) next.set(name, levels);
      else next.delete(name);
      return next;
    });
  }

  async function addManual() {
    const name = manualName.trim();
    if (!name || manualBusy || busy) return;
    let model = selected.get(name) ?? catalog.find((item) => item.name === name);
    // Said at the field, which keeps focus.
    if (isAdded(model ?? { ...NO_CAPABILITIES, name })) {
      setManualTaken(name);
      return;
    }
    if (!model) {
      const request = new AbortController();
      setLookup(request);
      const defaults = await getModelDefaults(browserApi, name, providerType, mode, request.signal);
      if (request.signal.aborted) return;
      setLookup(null);
      const source = { ...(defaults ?? NO_CAPABILITIES), name };
      model = source;
      setManualSources((previous) => new Map(previous).set(name, source));
    }
    const next = new Map(currentSelection.current).set(name, model);
    setSelected(next);
    setManualName("");
    // Focus stays in the field; the list shows the pick at the top.
    announce(t("models_selected_count", { count: next.size }));
    resetOutcome();
  }

  const selectedModels = useMemo(() => [...selected.values()], [selected]);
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
  async function validateBatch(batch: CatalogBatch, signal: AbortSignal): Promise<ProbeFailure[]> {
    const results = await Promise.all(
      batch.models.map(async (model) => {
        try {
          const result = await validateProviderModel(
            browserApi,
            batch.providerId,
            {
              model_name: model.name,
              model_type: batch.mode
            },
            signal
          );
          if (result.success) return null;
          if (result.code === "unsupported_bedrock_region") {
            return { model: model.name, message: modelRegionAdvice(t), blocked: true };
          }
          return {
            model: model.name,
            message:
              getErrorMessageForReason(result.code, t) ??
              result.error ??
              result.message ??
              t("model_validation_failed"),
            blocked: false
          };
        } catch (error) {
          // A refused route or failed HTTP request is not an overridable probe.
          return { model: model.name, message: modelAdminError(error, t), blocked: true };
        }
      })
    );
    return results.filter((result) => result !== null);
  }

  const create = useMutation({
    mutationFn: (batch: CatalogBatch) => createCatalogBatch(browserApi, batch),
    onSuccess: ({ total, failed, ids }) => {
      void queryClient.invalidateQueries({ queryKey: MODELS_KEY });
      resetOutcome();
      if (failed === 0) toast.success(t("models_added_count", { count: total }));
      else toast.warning(t("models_added_partial", { added: total - failed, total }));
      onCreated(ids);
    },
    onError: (error) => toastApiError(error, t, { message: modelAdminError(error, t) })
  });

  const busy = create.isPending || validation !== null;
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
    const model = needsLimits[0];
    if (!model) return false;
    return focus.focus(
      `${model.name}:${model.max_input_tokens ? "max_output_tokens" : "max_input_tokens"}`
    );
  }

  async function handleCreate() {
    if (busy || manualBusy) return;
    if (selected.size === 0 || needsLimits.length > 0) {
      flushSync(() => setSubmitted(true));
      focusFirstProblem();
      return;
    }
    if (review && canOverride) {
      if (!createAnyway) {
        acknowledgeRef.current?.focus();
        return;
      }
      resetOutcome();
      create.mutate(review.batch);
      return;
    }
    // All state updates replace entries. Both paths submit this exact snapshot,
    // even if React renders again before the last probe returns.
    const batch: CatalogBatch = {
      providerId,
      providerType,
      mode,
      models: selectedModels,
      hosting,
      embeddingFamily,
      ownLevels,
      selectedClassification:
        classificationId === NO_CLASSIFICATION ? null : { id: classificationId }
    };
    resetOutcome();
    const request = new AbortController();
    setValidation(request);
    const failures = await validateBatch(batch, request.signal);
    // A provider or type change invalidates both warnings and successful probes,
    // even if the transport delivered the response after cancellation.
    if (request.signal.aborted) return;
    if (failures.length > 0) {
      flushSync(() => {
        setReview({ batch, failures });
        setValidation(null);
      });
      (acknowledgeRef.current ?? blockedRef.current)?.focus();
      return;
    }
    setValidation(null);
    create.mutate(batch);
  }

  function leaveSelection(target: "back" | ModelKind) {
    if (target === "back") {
      onBack();
      return;
    }
    onModeChange?.(target);
  }

  function confirmDiscard(target: "back" | ModelKind) {
    if (busy || target === mode) return;
    if (selected.size || manualName.trim()) setDiscardFor(target);
    else leaveSelection(target);
  }

  const noSelection = submitted && selected.size === 0;

  const content = (
    <div className="flex flex-col gap-5" inert={busy}>
      {discardFor && (
        <ConfirmDialogControlled
          open
          onOpenChange={(open) => {
            if (!open) setDiscardFor(null);
          }}
          title={t("model_discard_title")}
          description={t("model_discard_description")}
          confirmLabel={t("model_discard_confirm")}
          onConfirm={() => {
            setDiscardFor(null);
            leaveSelection(discardFor);
          }}
        />
      )}
      {modes.length > 1 && onModeChange && (
        <Selector
          label={t("model_type")}
          options={modes.map((value) => ({ value, label: typeLabel(value) }))}
          value={mode}
          onChange={(value) => {
            const target = modes.find((option) => option === value);
            if (target) confirmDiscard(target);
          }}
        />
      )}

      <Selector
        label={t("hosting_region")}
        options={HOSTING_REGIONS.map((value) => ({ value, label: t(`hosting_${value}`) }))}
        value={hosting}
        onChange={(value) => {
          if (isHostingRegion(value)) {
            setHosting(value);
            resetOutcome();
          }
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
            if (isEmbeddingFamily(value)) {
              setEmbeddingFamily(value);
              resetOutcome();
            }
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
          onChange={(value) => {
            setClassificationId(value);
            resetOutcome();
          }}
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
              <Text type="supporting">{countText}</Text>
              {listed.length === 0 ? (
                <Text type="supporting">{t("no_models_found")}</Text>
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
                        isDisabled={added || busy}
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
              setLookup(null);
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

      {review && (
        <div className="flex flex-col gap-3">
          {/* Mounted by the press on the create button: announced as an alert. A Banner's
              own role="alert" covers its title and description only, so the alert is around
              the banner: which models failed, and why, is its content. */}
          <div ref={blockedRef} role="alert" tabIndex={-1}>
            <Banner
              status={canOverride ? "warning" : "error"}
              title={
                canOverride ? t("model_validation_warning_title") : t("model_validation_blocked")
              }
              collapsible={false}
            >
              <ul className="flex flex-col gap-1.5">
                {review.failures.map((failure) => (
                  <li
                    key={failure.model}
                    className="flex flex-wrap items-center gap-2 text-sm [overflow-wrap:anywhere]"
                  >
                    <Token label={failure.model} size="sm" />
                    <span className="text-ax-text-secondary">{failure.message}</span>
                  </li>
                ))}
              </ul>
            </Banner>
          </div>
          {canOverride && (
            <CheckboxInput
              ref={acknowledgeRef}
              label={t("model_validation_create_anyway_ack")}
              value={createAnyway}
              onChange={setCreateAnyway}
            />
          )}
        </div>
      )}
    </div>
  );

  const footer = (
    <div className="flex flex-wrap justify-end gap-2">
      <Button label={t("back")} isDisabled={busy} onClick={() => confirmDiscard("back")} />
      <Button
        variant="primary"
        label={canOverride ? t("create_anyway") : t("add_n_models", { count: selected.size })}
        // Keeps focus while models are validated and created.
        isLoading={busy || manualBusy}
        isInterruptible
        onClick={() => void handleCreate()}
      />
    </div>
  );

  return frame(content, footer);
}
