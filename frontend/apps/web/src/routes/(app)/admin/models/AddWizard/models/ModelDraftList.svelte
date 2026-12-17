<!-- Copyright (c) 2026 Sundsvalls Kommun -->

<!--
  Read-only list of model drafts already queued by the user. Each row exposes
  a "Test" action that calls `validateModel()` against the actual provider,
  and a "Remove" action.
-->

<script lang="ts">
  import { SvelteMap } from "svelte/reactivity";
  import { EneoError } from "@eneo/eneo-js";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Zap from "@lucide/svelte/icons/zap";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { Button } from "$lib/components/ui/button/index.js";
  import { m } from "$lib/paraglide/messages";
  import { getEneo } from "$lib/core/Eneo";
  import { getErrorMessage, getProviderFailureMessage } from "$lib/core/errors";
  import type { WizardModelDraft } from "../wizardState";
  import type { ModelType } from "./draft";

  let {
    models = $bindable(),
    providerId,
    modelType
  }: {
    models: WizardModelDraft[];
    providerId: string | null;
    modelType: ModelType;
  } = $props();

  const eneo = getEneo();

  type ValidationStatus = "testing" | "success" | "error";
  type ValidationState = { status: ValidationStatus; message?: string };

  // Test results belong to a draft, even if a different row is removed mid-request.
  const validationStates = new SvelteMap<WizardModelDraft, ValidationState>();

  async function testModel(model: WizardModelDraft) {
    if (!providerId) return;
    validationStates.set(model, { status: "testing" });
    let outcome: ValidationState;
    try {
      const result = await eneo.modelProviders.validateModel(
        { id: providerId },
        { model_name: model.name, model_type: modelType }
      );
      outcome = result.success
        ? { status: "success", message: m.model_test_success() }
        : {
            status: "error",
            message: getProviderFailureMessage(result.code) ?? result.error ?? m.model_test_failed()
          };
    } catch (error: unknown) {
      outcome = {
        status: "error",
        message:
          error instanceof EneoError ? getErrorMessage(error) : m.model_test_connection_error()
      };
    }
    if (validationStates.has(model)) validationStates.set(model, outcome);
  }

  function removeModel(model: WizardModelDraft) {
    validationStates.delete(model);
    models = models.filter((candidate) => candidate !== model);
  }
</script>

{#if models.length > 0}
  <section class="flex flex-col gap-2" aria-label={m.models_to_add_other({ count: models.length })}>
    <h4 class="text-muted-foreground text-sm font-medium">
      {models.length === 1
        ? m.models_to_add_one({ count: models.length })
        : m.models_to_add_other({ count: models.length })}
    </h4>

    <ul class="flex flex-col gap-2">
      {#each models as model (model)}
        {@const vs = validationStates.get(model)}
        <li
          class="border-border bg-background flex items-center justify-between rounded-lg border p-3"
        >
          <div class="flex min-w-0 flex-1 flex-col">
            <span class="text-foreground font-medium">{model.displayName}</span>
            <span class="text-muted-foreground text-sm">{model.name}</span>
            {#if vs?.status === "error" && vs.message}
              <span class="text-destructive mt-1 text-xs">{vs.message}</span>
            {/if}
          </div>

          <div class="ml-2 flex shrink-0 items-center gap-1">
            {#if vs?.status === "testing"}
              <LoaderCircle class="text-muted-foreground size-4 animate-spin" aria-hidden="true" />
            {:else if vs?.status === "success"}
              <CircleCheck class="text-positive-default size-4" aria-label={vs.message} />
            {:else if vs?.status === "error"}
              <CircleX class="text-destructive size-4" aria-label={vs.message} />
            {/if}

            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              onclick={() => testModel(model)}
              disabled={vs?.status === "testing" || !providerId}
              title={m.test_model()}
              aria-label={m.test_model()}
            >
              <Zap />
            </Button>

            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              onclick={() => removeModel(model)}
              title={m.remove()}
              aria-label={m.remove()}
              class="text-muted-foreground hover:text-destructive"
            >
              <Trash2 />
            </Button>
          </div>
        </li>
      {/each}
    </ul>
  </section>
{/if}
