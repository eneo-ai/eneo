<!-- Copyright (c) 2026 Sundsvalls Kommun -->

<!--
  Three-step wizard for adding a model provider and one or more models.

  Responsibilities of this orchestrator:
    1. Own the wizard data + current step.
    2. Mount the shadcn Dialog and the step indicator.
    3. Route between Step 1 (provider), Step 2 (credentials) and Step 3 (models).
    4. Validate models against the provider before creating, and offer a
       "create anyway" escape hatch when validation produces warnings.

  What is intentionally NOT here:
    - Field-level rendering — lives in the step children.
    - Provider/field metadata — comes from `modelProviderCapabilities`.
    - Hosting options — come from `lib/features/ai-models/hosting`.
-->

<script lang="ts">
  import { onMount, untrack } from "svelte";
  import ConfirmDialog from "$lib/components/ConfirmDialog.svelte";
  import { fly, fade } from "svelte/transition";
  import { cubicOut } from "svelte/easing";
  import { invalidate } from "$app/navigation";
  import type { Writable } from "svelte/store";
  import { EneoError, type ModelProviderPublic } from "@eneo/eneo-js";
  import { getEneo } from "$lib/core/Eneo";
  import { m } from "$lib/paraglide/messages";
  import { toast } from "$lib/components/toast";
  import { getErrorMessage, getProviderFailureMessage, toastError } from "$lib/core/errors";
  import * as Dialog from "$lib/components/ui/dialog/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";

  import StepProvider from "./StepProvider.svelte";
  import StepCredentials from "./StepCredentials.svelte";
  import StepModels from "./StepModels.svelte";
  import Stepper, { type Step } from "./Stepper.svelte";
  import {
    getModelProviderCapabilities,
    type ModelProviderCapabilities
  } from "../modelProviderCapabilities";
  import {
    createWizardData,
    type ProviderSelection,
    type WizardData,
    type WizardStepId,
    type WizardModelDraft
  } from "./wizardState";
  import {
    createEmptyDraft,
    draftToWizardModel,
    isDraftComplete,
    isCostValueOverflow,
    MAX_COST_INPUT,
    type ModelType
  } from "./models/draft";

  let {
    openController,
    providers = [],
    favoriteProviders = [],
    /** Pre-selected provider when entering from a "Add Model" button. */
    preSelectedProviderId = null,
    onModelsCreated,
    modelType = "completion"
  }: {
    openController: Writable<boolean>;
    providers?: ModelProviderPublic[];
    favoriteProviders?: string[];
    preSelectedProviderId?: string | null;
    modelType?: ModelType;
    onModelsCreated?: (ids: string[]) => void | Promise<void>;
  } = $props();

  const eneo = getEneo();

  // --- Open state bridging ------------------------------------------------
  // The host page passes a `Writable<boolean>` (legacy contract). We bridge
  // that to a runes-friendly local boolean so shadcn Dialog's `bind:open`
  // works, then mirror writes back to the store. The two-way sync is
  // self-stabilising: the subscribe callback updates the local state, the
  // effect writes back the same value, and Svelte's $state short-circuits
  // when the value doesn't change, so no infinite loop.

  let dialogOpen = $state(false);

  onMount(() => {
    const unsubscribe = openController.subscribe((value) => {
      if (!value && dialogOpen && phase === "creating") {
        openController.set(true);
        return;
      }
      dialogOpen = value;
    });
    return () => {
      unsubscribe();
      validation?.abort();
    };
  });

  $effect(() => {
    openController.set(dialogOpen);
  });

  // --- Capabilities -------------------------------------------------------
  // Lazy load on first open. The capabilities module owns the global cache,
  // so subsequent opens are free.

  let capabilities = $state<ModelProviderCapabilities | null>(null);
  let capabilitiesLoading = $state(false);

  async function ensureCapabilities() {
    if (capabilities || capabilitiesLoading) return;
    capabilitiesLoading = true;
    try {
      capabilities = await getModelProviderCapabilities(eneo);
    } catch {
      // Steps fall back gracefully via `resolveProviderFields(null, ...)`.
    } finally {
      capabilitiesLoading = false;
    }
  }

  // --- Wizard data --------------------------------------------------------

  let wizardData = $state<WizardData>(untrack(() => createWizardData(modelType)));
  let requestedProvider = $state<ProviderSelection | null>(null);
  let currentStep = $state<WizardStepId>("provider");
  let stepDirection = $state<"forward" | "backward">("forward");

  // The form and queue belong to the same provider, even while the user
  // goes back to the provider list or reviews validation warnings.
  const pendingDraft = $derived(
    isDraftComplete(wizardData.draft, modelType) ? draftToWizardModel(wizardData.draft) : null
  );
  const canFinish = $derived(wizardData.models.length > 0 || pendingDraft !== null);
  let createdIds: string[] = [];

  // --- Open transitions --------------------------------------------------
  // Initialise once per open. We previously did this in a `$:` block which
  // would fire on every reactive change and could bounce the user back to
  // step 3 after they navigated away. An $effect that depends on dialogOpen
  // (and not the data we mutate) avoids that loop.

  let didInitialiseForThisOpen = false;
  $effect(() => {
    if (dialogOpen && !didInitialiseForThisOpen) {
      didInitialiseForThisOpen = true;
      notifyOnClose = true;
      void ensureCapabilities();
      resetWizardForOpen();
    } else if (!dialogOpen && didInitialiseForThisOpen) {
      validation?.abort();
      didInitialiseForThisOpen = false;
    }
  });

  function resetWizardForOpen() {
    createdIds = [];
    requestedProvider = null;
    error = null;
    review = null;
    phase = "idle";
    stepDirection = "forward";
    const matched = providers.find((p) => p.id === preSelectedProviderId);
    wizardData = createWizardData(
      modelType,
      preSelectedProviderId
        ? {
            providerId: preSelectedProviderId,
            providerType: matched?.provider_type ?? "openai",
            isNew: false
          }
        : undefined
    );
    currentStep = preSelectedProviderId ? "models" : "provider";
  }

  // --- Step navigation ---------------------------------------------------

  const STEP_ORDER: WizardStepId[] = ["provider", "credentials", "models"];

  const steps: Step[] = $derived([
    { id: "provider", label: m.wizard_step_provider() },
    { id: "credentials", label: m.wizard_step_credentials(), canJumpTo: wizardData.isNew },
    {
      id: "models",
      label: m.wizard_step_models(),
      canJumpTo: !wizardData.isNew && !!wizardData.providerId
    }
  ]);

  function jumpToStep(id: string) {
    const next = id as WizardStepId;
    stepDirection =
      STEP_ORDER.indexOf(next) > STEP_ORDER.indexOf(currentStep) ? "forward" : "backward";
    currentStep = next;
  }

  function previousStep() {
    stepDirection = "backward";
    if (currentStep === "credentials") {
      currentStep = "provider";
    } else if (currentStep === "models") {
      // Skip the credentials step on the way back when the user picked an
      // existing provider — we never visited it on the way forward.
      currentStep = wizardData.isNew ? "credentials" : "provider";
    }
  }

  // --- Step events ------------------------------------------------------

  function handleProviderSelected(provider: ProviderSelection) {
    if (
      provider.providerId !== wizardData.providerId &&
      (wizardData.models.length ||
        wizardData.draft.name.trim() ||
        wizardData.draft.displayName.trim())
    ) {
      requestedProvider = provider;
      return;
    }
    selectProvider(provider);
  }

  function selectProvider(provider: ProviderSelection) {
    if (provider.isNew || provider.providerId !== wizardData.providerId) {
      wizardData = createWizardData(modelType, provider);
      review = null;
      error = null;
    }
    stepDirection = "forward";
    currentStep = provider.isNew ? "credentials" : "models";
  }

  function handleCredentialsCompleted(detail: { providerId: string }) {
    // The credentials step can still be mounted during its exit transition.
    if (!dialogOpen || currentStep !== "credentials") return;
    selectProvider({ ...detail, providerType: wizardData.providerType, isNew: false });
  }

  // --- Model creation ---------------------------------------------------

  let phase = $state<"idle" | "validating" | "creating">("idle");
  let validation: AbortController | null = null;

  function cancelValidation() {
    validation?.abort();
    validation = null;
    phase = "idle";
  }

  function handleDismiss(event: Event) {
    // A confirmed batch is not transactional. Only validation is cancellable.
    if (phase === "idle") return;
    event.preventDefault();
    if (phase === "validating") cancelValidation();
  }

  const isSubmitting = $derived(phase !== "idle");
  let error = $state<string | null>(null);

  // Keep the validated batch together. Confirming a warning must never
  // re-read the destination from a later selection.
  type Batch = { providerId: string; models: WizardModelDraft[] };
  type Validation = { warnings: string[]; blocked: boolean };
  let review = $state.raw<(Batch & Validation) | null>(null);

  async function finishWizard() {
    if (isSubmitting || review?.blocked) return;
    const session = wizardData;
    const controller = new AbortController();
    error = null;
    const confirmed = review;

    try {
      const providerId = confirmed?.providerId ?? session.providerId;
      if (!providerId) throw new Error(m.no_provider_selected());
      const modelsToCreate = confirmed?.models ?? [
        ...session.models,
        ...(pendingDraft ? [pendingDraft] : [])
      ];
      if (modelsToCreate.length === 0) throw new Error(m.add_at_least_one_model());

      for (const model of modelsToCreate) {
        if (
          isCostValueOverflow(model.inputCostPerToken) ||
          isCostValueOverflow(model.outputCostPerToken) ||
          isCostValueOverflow(model.costPerMinute, true) ||
          isCostValueOverflow(model.costPerImage, true)
        ) {
          throw new Error(m.cost_value_too_large({ max: MAX_COST_INPUT.toLocaleString("en-US") }));
        }
      }

      if (!confirmed) {
        phase = "validating";
        validation = controller;
        const outcome = await validateBatch(modelsToCreate, providerId, controller.signal);
        if (controller.signal.aborted || !dialogOpen || session !== wizardData) return;
        validation = null;
        if (outcome.warnings.length > 0) {
          review = { providerId, models: modelsToCreate, ...outcome };
          return;
        }
      }
      review = null;
      phase = "creating";
      await createModels(modelsToCreate, providerId);
    } catch (e: unknown) {
      if (controller.signal.aborted || session !== wizardData) return;
      error = getErrorMessage(e);
      toastError(e, m.failed_to_create_model());
    } finally {
      if (!controller.signal.aborted && session === wizardData) {
        validation = null;
        phase = "idle";
      }
    }
  }

  async function validateBatch(
    models: WizardModelDraft[],
    providerId: string,
    signal: AbortSignal
  ): Promise<Validation> {
    const warnings: string[] = [];
    let blocked = false;
    for (const model of models) {
      if (signal.aborted) break;
      try {
        const result = await eneo.modelProviders.validateModel(
          { id: providerId },
          { model_name: model.name, model_type: modelType },
          signal
        );
        if (!result.success) {
          if (result.code === "unsupported_bedrock_region") blocked = true;
          warnings.push(
            `${model.name}: ${getProviderFailureMessage(result.code) ?? result.error ?? m.model_test_failed()}`
          );
        }
      } catch (error: unknown) {
        // Only a completed probe can be overridden. A rejected route or an
        // interrupted validation request needs a new, successful submission.
        blocked = true;
        const message =
          error instanceof EneoError && error.response?.code === "unsupported_bedrock_region"
            ? m.model_region_edit()
            : getErrorMessage(error);
        warnings.push(`${model.name}: ${message}`);
      }
    }
    return { warnings, blocked };
  }

  async function createModels(models: WizardModelDraft[], providerId: string) {
    // Track per-model outcomes: a single throw mid-loop would leave the
    // already-created rows queued in wizardData.models, so the user could
    // not retry without hitting duplicate-name errors on the backend.
    const session = wizardData;
    const succeeded: WizardModelDraft[] = [];
    const failures: { model: WizardModelDraft; error: unknown }[] = [];

    for (const model of models) {
      try {
        const created = await createOneModel(model, providerId);
        if (session !== wizardData || !dialogOpen) {
          await invalidate("admin:models:load");
          return;
        }
        if (created) createdIds.push(created.id);
        succeeded.push(model);
      } catch (err) {
        if (session !== wizardData || !dialogOpen) return;
        failures.push({ model, error: err });
      }
    }

    // Drop the succeeded entries from the wizard list so a retry only
    // resubmits what actually failed. wizardData.models keeps reference
    // identity with the source array, so filter on identity.
    // pendingDraft is pushed into modelsToCreate by reference in finishWizard,
    // so if it succeeded it must be cleared too — otherwise the next finish
    // resubmits it and the backend rejects on duplicate name.
    if (succeeded.length > 0) {
      wizardData.models = wizardData.models.filter((m) => !succeeded.includes(m));
      if (pendingDraft && succeeded.includes(pendingDraft)) {
        wizardData.draft = createEmptyDraft(modelType, wizardData.providerType);
      }
    }

    if (failures.length === 0) {
      toast.success(
        models.length === 1
          ? m.model_created_success()
          : m.models_created_success({ count: models.length })
      );
      await reloadAndClose();
      return;
    }

    if (succeeded.length === 0) {
      // All failed — propagate the first error so the dialog's catch
      // sets the error banner and the dialog stays open.
      throw failures[0].error;
    }

    // Partial: surface a warning that names the failing models and
    // leave the dialog open with only the failed rows still queued.
    const failedNames = failures.map((f) => f.model.name).join(", ");
    toast.warning(
      m.models_partially_created({
        succeeded: succeeded.length,
        total: models.length,
        failed: failedNames
      })
    );
  }

  async function createOneModel(
    model: WizardModelDraft,
    providerId: string
  ): Promise<{ id: string } | undefined> {
    if (modelType === "completion") {
      return eneo.tenantModels.createCompletion({
        provider_id: providerId,
        name: model.name,
        display_name: model.displayName,
        family: model.family ?? "openai",
        max_input_tokens: model.maxInputTokens,
        max_output_tokens: model.maxOutputTokens,
        vision: model.vision ?? false,
        reasoning: model.reasoning ?? false,
        ...(model.reasoningEffortOptions !== undefined
          ? { reasoning_effort_options: model.reasoningEffortOptions }
          : {}),
        supports_tool_calling: model.supportsToolCalling ?? false,
        hosting: model.hosting ?? "swe",
        is_active: true,
        description: model.description ?? null,
        input_cost_per_token: model.inputCostPerToken ?? null,
        output_cost_per_token: model.outputCostPerToken ?? null,
        security_classification: model.securityClassification
          ? { id: model.securityClassification.id }
          : null
      });
    }
    if (modelType === "embedding") {
      return eneo.tenantModels.createEmbedding({
        provider_id: providerId,
        name: model.name,
        display_name: model.displayName,
        family: model.family ?? "openai",
        dimensions: model.dimensions ?? undefined,
        max_input: model.maxInput ?? undefined,
        hosting: model.hosting ?? "swe",
        is_active: true,
        description: model.description ?? null,
        input_cost_per_token: model.inputCostPerToken ?? null,
        output_cost_per_token: model.outputCostPerToken ?? null,
        security_classification: model.securityClassification
          ? { id: model.securityClassification.id }
          : null
      });
    }
    if (modelType === "transcription") {
      return eneo.tenantModels.createTranscription({
        provider_id: providerId,
        name: model.name,
        display_name: model.displayName,
        family: model.family ?? "openai",
        hosting: model.hosting ?? "swe",
        is_active: true,
        description: model.description ?? null,
        cost_per_minute: model.costPerMinute ?? null,
        security_classification: model.securityClassification
          ? { id: model.securityClassification.id }
          : null
      });
    }
    if (modelType === "rerank") {
      return eneo.tenantModels.createRerank({
        provider_id: providerId,
        name: model.name,
        display_name: model.displayName,
        family: model.family ?? "openai",
        hosting: model.hosting ?? "swe",
        is_active: true,
        description: model.description ?? null,
        candidate_factor: model.candidateFactor,
        max_candidates: model.maxCandidates,
        security_classification: model.securityClassification
          ? { id: model.securityClassification.id }
          : null
      });
    }
    return eneo.tenantModels.createImage({
      provider_id: providerId,
      name: model.name,
      display_name: model.displayName,
      family: model.family ?? "openai",
      hosting: model.hosting ?? "swe",
      is_active: true,
      description: model.description ?? null,
      cost_per_image: model.costPerImage ?? null,
      default_size: model.defaultSize ?? "auto",
      default_quality: model.defaultQuality ?? "auto",
      security_classification: model.securityClassification
        ? { id: model.securityClassification.id }
        : null
    });
  }

  let notifyOnClose = false;

  async function reloadAndClose() {
    const session = wizardData;
    await Promise.all([invalidate("admin:model-providers:load"), invalidate("admin:models:load")]);
    if (session !== wizardData) return;
    notifyOnClose = true;
    dialogOpen = false;
  }

  async function onOpenChangeComplete(open: boolean) {
    if (!open && notifyOnClose) {
      notifyOnClose = false;
      await onModelsCreated?.([...createdIds]);
    }
  }

  // --- Transitions ------------------------------------------------------

  const transitionDuration = 250;
  const flyX = $derived(stepDirection === "forward" ? 24 : -24);
</script>

<Dialog.Root bind:open={dialogOpen} {onOpenChangeComplete}>
  <Dialog.Content
    class="flex max-h-[90vh] flex-col gap-0 p-0 sm:max-w-3xl"
    showCloseButton={false}
    restoreScrollDelay={0}
    onEscapeKeydown={handleDismiss}
    onInteractOutside={handleDismiss}
  >
    <Dialog.Header class="from-secondary/50 gap-6 bg-gradient-to-b to-transparent px-6 pt-6 pb-4">
      <Dialog.Title>{m.add_provider_and_models()}</Dialog.Title>
      <div inert={isSubmitting || !!review}>
        <Stepper
          {steps}
          currentId={currentStep}
          onJump={jumpToStep}
          aria-label={m.add_provider_and_models()}
        />
      </div>
    </Dialog.Header>

    <div class="min-h-0 flex-1 overflow-y-auto px-8 py-6">
      {#if error}
        <div
          class="border-destructive bg-destructive/10 text-destructive mb-4 border-l-2 px-4 py-2 text-sm"
          role="alert"
        >
          {error}
        </div>
      {/if}

      {#if review}
        <div
          class="border-warning-default/30 bg-warning-dimmer/50 flex items-start gap-3 rounded-lg border p-4"
          role="alert"
        >
          <TriangleAlert
            class="text-warning-default mt-0.5 h-5 w-5 flex-shrink-0"
            aria-hidden="true"
          />
          <div class="flex-1">
            <p class="text-warning-stronger text-sm font-medium">
              {review.blocked ? m.model_validation_blocked() : m.model_validation_warning_title()}
            </p>
            <ul class="mt-2 space-y-1">
              {#each review.warnings as warning, i (i)}
                <li class="text-warning-default text-sm [overflow-wrap:anywhere]">{warning}</li>
              {/each}
            </ul>
          </div>
        </div>
      {:else}
        <div
          class="grid min-h-[380px] items-start overflow-hidden"
          style="grid-template: 1fr / 1fr;"
        >
          {#key currentStep}
            <div
              inert={isSubmitting}
              in:fly={{
                x: flyX,
                duration: transitionDuration,
                delay: transitionDuration * 0.4,
                easing: cubicOut,
                opacity: 0
              }}
              out:fade={{ duration: transitionDuration * 0.35 }}
              class="w-full"
              style="grid-area: 1 / 1;"
            >
              {#if currentStep === "provider"}
                <StepProvider
                  {providers}
                  {favoriteProviders}
                  {capabilities}
                  selectedProviderId={wizardData.providerId}
                  onSelect={handleProviderSelected}
                />
              {:else if currentStep === "credentials"}
                <StepCredentials
                  providerType={wizardData.providerType}
                  {capabilities}
                  onComplete={handleCredentialsCompleted}
                  onBack={previousStep}
                />
              {:else if currentStep === "models"}
                <StepModels
                  {modelType}
                  {capabilities}
                  providerType={wizardData.providerType}
                  providerId={wizardData.providerId}
                  bind:models={wizardData.models}
                  bind:draft={wizardData.draft}
                  onBack={previousStep}
                  onSkip={reloadAndClose}
                />
              {/if}
            </div>
          {/key}
        </div>
      {/if}
    </div>

    <div class="border-border flex justify-end gap-2 border-t px-6 py-4">
      {#if review}
        <Button variant="outline" onclick={() => (review = null)}>{m.back()}</Button>
        {#if !review.blocked}
          <Button onclick={finishWizard}>{m.create_anyway()}</Button>
        {/if}
      {:else}
        <Button
          variant="outline"
          onclick={phase === "validating" ? cancelValidation : reloadAndClose}
          disabled={phase === "creating"}>{m.cancel()}</Button
        >
        {#if currentStep === "models"}
          <Button onclick={finishWizard} disabled={isSubmitting || !canFinish}>
            {#if isSubmitting}
              <LoaderCircle class="animate-spin" aria-hidden="true" />
            {/if}
            {phase === "validating"
              ? m.validating_models()
              : isSubmitting
                ? m.creating()
                : m.finish()}
          </Button>
        {/if}
      {/if}
    </div>
  </Dialog.Content>
</Dialog.Root>

<ConfirmDialog
  bind:open={
    () => requestedProvider !== null,
    (open) => {
      if (!open) requestedProvider = null;
    }
  }
  title={m.change_model_provider()}
  description={m.discard_provider_models()}
  confirmLabel={m.discard_changes()}
  onConfirm={() => {
    if (requestedProvider) selectProvider(requestedProvider);
  }}
/>
