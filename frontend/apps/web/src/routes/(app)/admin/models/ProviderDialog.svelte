<!-- Copyright (c) 2026 Sundsvalls Kommun -->

<!--
  Edit an existing model provider. Provider creation now happens through the
  AddWizard's StepCredentials, so this dialog only handles edits.

  Field metadata (which fields, required, secret, in credentials/config) is
  read from the cached `/capabilities` endpoint via `modelProviderCapabilities`.
  Labels, placeholders and hints come from the same shared helpers as the
  wizard so the two surfaces stay in sync.
-->

<script lang="ts">
  import type { ModelProviderPublic, OutboundHeaderOptions } from "@eneo/eneo-js";
  import type { Writable } from "svelte/store";
  import { onMount, untrack } from "svelte";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";

  import { invalidate } from "$app/navigation";
  import { getEneo } from "$lib/core/Eneo";
  import { m } from "$lib/paraglide/messages";
  import { toast } from "$lib/components/toast";
  import { getErrorMessage, toastError } from "$lib/core/errors";

  import * as Dialog from "$lib/components/ui/dialog/index.js";
  import * as Field from "$lib/components/ui/field/index.js";
  import { Input } from "$lib/components/ui/input/index.js";
  import { Switch } from "$lib/components/ui/switch/index.js";
  import { Button } from "$lib/components/ui/button/index.js";

  import ProviderGlyph from "./components/ProviderGlyph.svelte";
  import OutboundHeadersEditor from "./OutboundHeadersEditor.svelte";
  import OutboundHeadersPreview from "./OutboundHeadersPreview.svelte";
  import {
    headersPayload,
    isRowComplete,
    loadOutboundHeaderOptions,
    rowsFromHeaders,
    secretsKeptFromStorage,
    supportsOutboundHeaders,
    type HeaderRow
  } from "./outboundHeaders";
  import {
    formatProviderLabel,
    formatFieldLabel,
    getFieldHint,
    getFieldPlaceholder,
    getModelProviderCapabilities,
    resolveProviderFields,
    type ModelProviderCapabilities,
    type ModelProviderFieldDef
  } from "./modelProviderCapabilities";

  let {
    openController,
    provider
  }: {
    openController: Writable<boolean>;
    provider: ModelProviderPublic | null;
  } = $props();

  const eneo = getEneo();

  // --- Open-state bridge (Writable<boolean> ↔ runes) -------------------------
  let dialogOpen = $state(false);
  onMount(() => openController.subscribe((v) => (dialogOpen = v)));
  $effect(() => {
    openController.set(dialogOpen);
  });

  // --- Capabilities (lazy, cached) -------------------------------------------
  let capabilities = $state<ModelProviderCapabilities | null>(null);
  let capabilitiesLoading = $state(false);

  async function loadCapabilities() {
    if (capabilities || capabilitiesLoading) return;
    capabilitiesLoading = true;
    try {
      capabilities = await getModelProviderCapabilities(eneo);
    } catch {
      // Silently fall back — `resolveProviderFields` returns sensible defaults.
    } finally {
      capabilitiesLoading = false;
    }
  }

  // --- Outbound header options (lazy, cached) --------------------------------
  let headerOptions = $state<OutboundHeaderOptions | null>(null);
  let headerOptionsError = $state(false);

  async function loadHeaderOptions() {
    if (headerOptions) return;
    headerOptionsError = false;
    try {
      headerOptions = await loadOutboundHeaderOptions(eneo);
    } catch {
      // The editor offers a retry; until then headers are left unchanged.
      headerOptionsError = true;
    }
  }

  $effect(() => {
    if (dialogOpen) {
      void loadCapabilities();
    }
  });

  // Once per opening: a failure is retried from the editor, not by whichever
  // state this effect would otherwise happen to track.
  $effect(() => {
    if (dialogOpen) untrack(() => void loadHeaderOptions());
  });

  const fields: ModelProviderFieldDef[] = $derived(
    resolveProviderFields(capabilities, provider?.provider_type ?? "")
  );

  // --- Form state ------------------------------------------------------------
  let providerName = $state("");
  let isActive = $state(true);
  let isEditingApiKey = $state(false);
  let fieldValues = $state<Record<string, string>>({});
  let headerRows = $state<HeaderRow[]>([]);
  let seededHeaders = $state("");

  const headersEditable = $derived(
    supportsOutboundHeaders(headerOptions, provider?.provider_type ?? "")
  );
  const headersComplete = $derived(headerRows.every((row) => isRowComplete(row, headerOptions)));
  const headersChanged = $derived(JSON.stringify(headersPayload(headerRows)) !== seededHeaders);

  // The endpoint the stored key was entered for, in comparable form.
  let seededEndpoint = $state("");

  /**
   * Canonical form for deciding whether an endpoint edit changes the
   * destination: scheme and host are case-insensitive, a default port equals
   * no port, and trailing slashes are ignored. The backend applies the same
   * rule and is authoritative.
   */
  function comparableEndpoint(value: string): string {
    const trimmed = value.trim();
    if (!trimmed) return "";
    try {
      const url = new URL(trimmed.includes("://") ? trimmed : `https://${trimmed}`);
      const path = url.pathname.replace(/\/+$/, "");
      return `${url.protocol}//${url.host}${path}${url.search}`.toLowerCase();
    } catch {
      return trimmed.replace(/\/+$/, "").toLowerCase();
    }
  }

  // A stored key is never sent to a destination it was not entered for, so
  // changing the endpoint of a provider that has a key means typing the key
  // again. Derived, not effect-driven, so the form cannot drift out of sync.
  const endpointChanged = $derived(
    comparableEndpoint(fieldValues.endpoint ?? "") !== seededEndpoint
  );
  const keyRequiredForEndpointChange = $derived(
    Boolean(provider?.masked_api_key) && endpointChanged
  );
  const showApiKeyInput = $derived(isEditingApiKey || keyRequiredForEndpointChange);
  // The same rule for stored secret header values and fallbacks.
  const secretsRequiredForEndpointChange = $derived(
    headersEditable && endpointChanged ? secretsKeptFromStorage(headerRows) : []
  );
  const secretsRequiredMessage = $derived(
    m.provider_endpoint_change_requires_secret_headers({
      names: secretsRequiredForEndpointChange.join(", ")
    })
  );

  let isSubmitting = $state(false);
  let error = $state<string | null>(null);

  // Re-seed every time the dialog opens for a particular provider. We seed on
  // the falling edge of dialogOpen too so a closed-then-reopened dialog
  // forgets unsaved edits — matches the EditModelDialog behaviour.
  let lastSeededFor: { id: string; open: boolean } | null = null;
  $effect(() => {
    if (!dialogOpen) {
      lastSeededFor = null;
      return;
    }
    if (!provider) return;
    if (lastSeededFor?.id === provider.id && lastSeededFor.open) return;

    providerName = provider.name;
    isActive = provider.is_active;
    isEditingApiKey = false;
    error = null;

    // Seed config fields. The api_key field intentionally starts empty —
    // the existing key is shown masked and only replaced if the user clicks
    // "Change" and types a new value.
    const next: Record<string, string> = { api_key: "" };
    if (provider.config) {
      for (const [key, val] of Object.entries(provider.config)) {
        next[key] = typeof val === "string" ? val : String(val ?? "");
      }
    }
    fieldValues = next;
    headerRows = rowsFromHeaders(provider.outbound_headers);
    seededHeaders = JSON.stringify(headersPayload(headerRows));
    seededEndpoint = comparableEndpoint(next.endpoint ?? "");

    lastSeededFor = { id: provider.id, open: true };
  });

  // --- Submit ----------------------------------------------------------------

  function buildPayload(): {
    name: string;
    config: Record<string, string>;
    is_active: boolean;
    credentials?: Record<string, string>;
    outbound_headers?: ReturnType<typeof headersPayload>;
  } {
    const credentials: Record<string, string> = {};
    const config: Record<string, string> = {};

    for (const field of fields) {
      const value = (fieldValues[field.name] ?? "").trim();

      if (field.name === "api_key") {
        // A stored key is only replaced when its input is open. Without a
        // stored key the input is always shown, so whatever it holds is sent.
        const keyHidden = Boolean(provider?.masked_api_key) && !showApiKeyInput;
        if (keyHidden || !value) continue;
        credentials[field.name] = value;
        continue;
      }

      if (!value) continue;
      if (field.in === "credentials") credentials[field.name] = value;
      else config[field.name] = value;
    }

    const payload: ReturnType<typeof buildPayload> = {
      name: providerName,
      config,
      is_active: isActive
    };
    if (Object.keys(credentials).length > 0) payload.credentials = credentials;
    // The list replaces the stored one, so only send it when the editor is
    // showing it; otherwise the stored headers stay as they are.
    if (headersEditable) payload.outbound_headers = headersPayload(headerRows);
    return payload;
  }

  async function handleSubmit() {
    if (!provider) return;
    error = null;

    if (!providerName.trim()) {
      error = m.provider_name_required();
      return;
    }
    // HTML `required` accepts blanks, which buildPayload() then drops.
    const keyField = fields.find((field) => field.name === "api_key");
    if (keyField?.required && !provider.masked_api_key && !(fieldValues.api_key ?? "").trim()) {
      error = m.api_credentials_required_for_provider();
      return;
    }
    if (keyRequiredForEndpointChange && !(fieldValues.api_key ?? "").trim()) {
      error = m.provider_endpoint_change_requires_key();
      return;
    }
    if (secretsRequiredForEndpointChange.length > 0) {
      error = secretsRequiredMessage;
      return;
    }

    isSubmitting = true;
    try {
      await eneo.modelProviders.update({ id: provider.id }, buildPayload());
      await invalidate("admin:model-providers:load");
      toast.success(m.provider_updated_success());
      dialogOpen = false;
    } catch (e: unknown) {
      error = getErrorMessage(e);
      toastError(e, m.failed_to_update_provider());
    } finally {
      isSubmitting = false;
    }
  }

  function handleCancel() {
    dialogOpen = false;
  }
</script>

<Dialog.Root bind:open={dialogOpen}>
  <Dialog.Content class="flex max-h-[90vh] flex-col gap-0 p-0 sm:max-w-2xl">
    <Dialog.Header class="px-6 pt-6 pb-2">
      <Dialog.Title>{m.edit_provider()}</Dialog.Title>
    </Dialog.Header>

    <form
      onsubmit={(event) => {
        event.preventDefault();
        void handleSubmit();
      }}
      class="flex min-h-0 flex-1 flex-col"
    >
      <div class="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-6 py-4">
        {#if error}
          <div
            class="border-destructive bg-destructive/10 text-destructive border-l-2 px-4 py-2 text-sm"
            role="alert"
          >
            {error}
          </div>
        {/if}

        {#if provider}
          <!-- Provider type — read-only in edit mode -->
          <Field.Field>
            <Field.Label>{m.provider_type()}</Field.Label>
            <div
              class="border-border bg-muted/40 flex items-center gap-3 rounded-lg border px-4 py-2.5"
            >
              <ProviderGlyph providerType={provider.provider_type} size="sm" />
              <span class="text-sm">{formatProviderLabel(provider.provider_type)}</span>
            </div>
          </Field.Field>

          <Field.Field>
            <Field.Label for="provider-name">{m.provider_name()}</Field.Label>
            <Input
              id="provider-name"
              bind:value={providerName}
              placeholder={m.provider_name_placeholder()}
              required
            />
            <Field.Description>{m.provider_name_hint()}</Field.Description>
          </Field.Field>

          {#each fields as field (field.name)}
            {#if field.name === "api_key"}
              <Field.Field>
                <Field.Label for="provider-{field.name}">
                  {formatFieldLabel(field.name)}
                </Field.Label>

                {#if provider.masked_api_key && !showApiKeyInput}
                  <div
                    class="border-border bg-muted/40 hover:border-foreground/30 flex items-center justify-between rounded-lg border px-4 py-2.5 transition-colors duration-150"
                  >
                    <span class="text-muted-foreground font-mono text-sm">
                      {provider.masked_api_key}
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onclick={() => (isEditingApiKey = true)}
                    >
                      {m.change()}
                    </Button>
                  </div>
                {:else}
                  <Input
                    id="provider-{field.name}"
                    type="password"
                    bind:value={fieldValues[field.name]}
                    placeholder={getFieldPlaceholder(field.name, provider.provider_type)}
                    autocomplete="new-password"
                    required={(field.required && !provider.masked_api_key) ||
                      keyRequiredForEndpointChange}
                  />
                  {#if keyRequiredForEndpointChange}
                    <Field.Description>
                      {m.provider_endpoint_change_requires_key()}
                    </Field.Description>
                  {:else if provider.masked_api_key}
                    <button
                      type="button"
                      class="text-muted-foreground hover:text-primary text-left text-xs underline transition-colors"
                      onclick={() => {
                        isEditingApiKey = false;
                        fieldValues[field.name] = "";
                      }}
                    >
                      {m.cancel_keep_current_key()} ({provider.masked_api_key})
                    </button>
                  {:else}
                    {@const hint = getFieldHint(
                      field.name,
                      field.required,
                      provider.provider_type,
                      "edit"
                    )}
                    {#if hint}<Field.Description>{hint}</Field.Description>{/if}
                  {/if}
                {/if}
              </Field.Field>
            {:else}
              {@const hint = getFieldHint(
                field.name,
                field.required,
                provider.provider_type,
                "edit"
              )}
              <Field.Field>
                <Field.Label for="provider-{field.name}">
                  {formatFieldLabel(field.name)}
                  {#if !field.required}
                    <span class="text-muted-foreground ml-1 text-xs font-normal"
                      >({m.optional()})</span
                    >
                  {/if}
                </Field.Label>
                <Input
                  id="provider-{field.name}"
                  type={field.secret ? "password" : "text"}
                  bind:value={fieldValues[field.name]}
                  placeholder={getFieldPlaceholder(field.name, provider.provider_type)}
                  required={field.required}
                />
                {#if hint}<Field.Description>{hint}</Field.Description>{/if}
              </Field.Field>
            {/if}
          {/each}

          {#if secretsRequiredForEndpointChange.length > 0}
            <p class="text-destructive text-sm" role="status">{secretsRequiredMessage}</p>
          {/if}

          <OutboundHeadersEditor
            providerType={provider.provider_type}
            options={headerOptions}
            bind:rows={headerRows}
            idPrefix="provider-header"
            endpoint={fieldValues.endpoint}
            optionsError={headerOptionsError}
            onRetry={loadHeaderOptions}
            editing
          />

          {#if headersEditable && (provider.outbound_headers?.length ?? 0) > 0}
            <OutboundHeadersPreview providerId={provider.id} hasUnsavedChanges={headersChanged} />
          {/if}

          <Field.Field orientation="horizontal" class="border-border mt-2 border-t pt-4">
            <Switch
              id="provider-is-active"
              checked={isActive}
              onCheckedChange={(v) => (isActive = v)}
            />
            <Field.Label for="provider-is-active">{m.provider_is_active()}</Field.Label>
          </Field.Field>
        {/if}
      </div>

      <div class="border-border flex justify-end gap-2 border-t px-6 py-4">
        <Button type="button" variant="outline" onclick={handleCancel}>{m.cancel()}</Button>
        <Button type="submit" disabled={isSubmitting || capabilitiesLoading || !headersComplete}>
          {#if isSubmitting}
            <LoaderCircle class="animate-spin" aria-hidden="true" />
            {m.saving()}
          {:else}
            {m.save_changes()}
          {/if}
        </Button>
      </div>
    </form>
  </Dialog.Content>
</Dialog.Root>
