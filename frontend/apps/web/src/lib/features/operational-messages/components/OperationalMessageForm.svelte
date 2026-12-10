<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Field from "$lib/components/ui/field/index.js";
  import { Input } from "$lib/components/ui/input/index.js";
  import { Label } from "$lib/components/ui/label/index.js";
  import * as RadioGroup from "$lib/components/ui/radio-group/index.js";
  import * as Select from "$lib/components/ui/select/index.js";
  import { Switch } from "$lib/components/ui/switch/index.js";
  import { Textarea } from "$lib/components/ui/textarea/index.js";
  import { getErrorMessage } from "$lib/core/errors";
  import { m } from "$lib/paraglide/messages";
  import { untrack } from "svelte";
  import {
    defaultShowInPublic,
    initialFormValues,
    MESSAGE_MAX_LENGTH,
    targetLabel,
    validateOperationalMessageForm,
    type OperationalMessageAdmin,
    type OperationalMessageFormErrors,
    type OperationalMessageScope,
    type OperationalMessageSeverity,
    type MessageTargets,
    type OperationalMessageWrite,
    type TargetOption
  } from "../operationalMessageForm";

  type Props = {
    /** The message being edited; leave out to create one. */
    initial?: OperationalMessageAdmin | null;
    targets: MessageTargets;
    /** The target a new message starts with. */
    defaultScope?: OperationalMessageScope;
    submitLabel: string;
    onSubmit: (payload: OperationalMessageWrite) => Promise<void>;
    onCancel: () => void;
  };

  const {
    initial = null,
    targets,
    defaultScope,
    submitLabel,
    onSubmit,
    onCancel
  }: Props = $props();

  type ScopeChoice = { scope: OperationalMessageScope; label: string };

  const choices: ScopeChoice[] = $derived(
    targets.kind === "admin"
      ? [
          {
            scope: "organisation",
            label: m.operational_messages_target_option_organisation()
          },
          { scope: "model", label: m.operational_messages_target_option_model() }
        ]
      : [
          { scope: "space", label: m.operational_messages_target_option_space() },
          { scope: "assistant", label: m.operational_messages_target_option_assistant() }
        ]
  );

  // The form starts from the props once; the dialog mounts a fresh form per message.
  const start = untrack(() => {
    const scopeType = defaultScope ?? (targets.kind === "admin" ? "organisation" : "space");
    return initialFormValues(initial, new Date(), {
      scopeType,
      scopeId: scopeType === "space" && targets.kind === "space" ? targets.spaceId : ""
    });
  });

  /** A message posted from a space keeps its target when an admin edits it centrally. */
  const locked = untrack(
    () => initial !== null && !choices.some((choice) => choice.scope === initial.scope_type)
  );

  let message = $state(start.message);
  let severity = $state<OperationalMessageSeverity>(start.severity);
  let startsAt = $state(start.startsAt);
  let endsAt = $state(start.endsAt);
  let noEnd = $state(start.noEnd);
  let scopeType = $state<OperationalMessageScope>(start.scopeType);
  let scopeId = $state(start.scopeId);
  let showInPublic = $state(start.showInPublic);

  let submitted = $state(false);
  let saving = $state(false);
  let saveError = $state<string | null>(null);

  const values = $derived({
    message,
    severity,
    startsAt,
    endsAt,
    noEnd,
    scopeType,
    scopeId,
    showInPublic
  });

  /** The models or assistants to choose from, for a target that needs one. */
  const options: TargetOption[] = $derived(
    scopeType === "model" && targets.kind === "admin"
      ? targets.models
      : scopeType === "assistant" && targets.kind === "space"
        ? targets.assistants
        : []
  );
  const optionLabel = $derived(
    scopeType === "model"
      ? m.operational_messages_model_label()
      : m.operational_messages_assistant_label()
  );

  function setScope(value: string) {
    const next = value as OperationalMessageScope;
    scopeType = next;
    scopeId = next === "space" && targets.kind === "space" ? targets.spaceId : "";
    // A new message follows the default for its target; an edited one keeps its choice.
    if (!initial) showInPublic = defaultShowInPublic(next);
  }
  const errors = $derived<OperationalMessageFormErrors>(
    submitted ? validateOperationalMessageForm(values).errors : {}
  );

  function setNoEnd(checked: boolean) {
    noEnd = checked;
    if (checked) endsAt = "";
  }

  async function submit(event: Event) {
    event.preventDefault();
    submitted = true;
    const { payload } = validateOperationalMessageForm(values);
    if (!payload) return;
    saving = true;
    saveError = null;
    try {
      await onSubmit(payload);
    } catch (failure) {
      saveError = getErrorMessage(failure, m.operational_messages_save_error());
    } finally {
      saving = false;
    }
  }
</script>

<form onsubmit={submit} novalidate class="space-y-5">
  <div class="space-y-2">
    <Label for="operational-message-text">
      {m.operational_messages_col_message()}
      <span class="text-destructive" aria-hidden="true">*</span>
      <span class="sr-only">{m.field_required()}</span>
    </Label>
    <Textarea
      id="operational-message-text"
      bind:value={message}
      rows={4}
      required
      maxlength={MESSAGE_MAX_LENGTH}
      aria-invalid={errors.message ? "true" : undefined}
      aria-describedby={errors.message
        ? "operational-message-text-error operational-message-text-count"
        : "operational-message-text-count"}
    />
    <p id="operational-message-text-count" class="text-muted text-xs">
      {m.operational_messages_characters({ count: message.length, max: MESSAGE_MAX_LENGTH })}
    </p>
    {#if errors.message}
      <p id="operational-message-text-error" class="text-destructive text-sm">{errors.message}</p>
    {/if}
  </div>

  {#if locked && initial}
    <div class="space-y-1">
      <p class="text-sm font-medium">{m.operational_messages_target_label()}</p>
      <p class="text-sm">{targetLabel(initial)}</p>
      <p class="text-muted text-xs">{m.operational_messages_target_locked_hint()}</p>
    </div>
  {:else}
    <Field.Set>
      <Field.Legend variant="label">{m.operational_messages_target_label()}</Field.Legend>
      <RadioGroup.Root value={scopeType} onValueChange={setScope} class="flex flex-col gap-2">
        {#each choices as choice (choice.scope)}
          <div class="flex items-center gap-2">
            <RadioGroup.Item id="operational-message-scope-{choice.scope}" value={choice.scope} />
            <Label for="operational-message-scope-{choice.scope}">{choice.label}</Label>
          </div>
        {/each}
      </RadioGroup.Root>
    </Field.Set>

    {#if scopeType === "model" || scopeType === "assistant"}
      <div class="space-y-2">
        <Label for="operational-message-target">
          {optionLabel}
          <span class="text-destructive" aria-hidden="true">*</span>
          <span class="sr-only">{m.field_required()}</span>
        </Label>
        <Select.Root type="single" value={scopeId} onValueChange={(value) => (scopeId = value)}>
          <Select.Trigger
            id="operational-message-target"
            class="w-full"
            aria-invalid={errors.scopeId ? "true" : undefined}
            aria-describedby={errors.scopeId ? "operational-message-target-error" : undefined}
          >
            <span data-slot="select-value">
              {options.find((option) => option.id === scopeId)?.name ??
                m.operational_messages_choose_placeholder()}
            </span>
          </Select.Trigger>
          <Select.Content>
            {#each options as option (option.id)}
              <Select.Item value={option.id} label={option.name}>{option.name}</Select.Item>
            {/each}
          </Select.Content>
        </Select.Root>
        {#if errors.scopeId}
          <p id="operational-message-target-error" class="text-destructive text-sm">
            {errors.scopeId}
          </p>
        {/if}
      </div>
    {/if}
  {/if}

  <Field.Set>
    <Field.Legend variant="label">{m.operational_messages_col_severity()}</Field.Legend>
    <RadioGroup.Root
      value={severity}
      onValueChange={(value) => (severity = value as OperationalMessageSeverity)}
      class="flex flex-wrap gap-4"
    >
      <div class="flex items-center gap-2">
        <RadioGroup.Item id="operational-message-severity-info" value="info" />
        <Label for="operational-message-severity-info">
          {m.operational_messages_severity_info()}
        </Label>
      </div>
      <div class="flex items-center gap-2">
        <RadioGroup.Item id="operational-message-severity-warning" value="warning" />
        <Label for="operational-message-severity-warning">
          {m.operational_messages_severity_warning()}
        </Label>
      </div>
    </RadioGroup.Root>
  </Field.Set>

  <div class="grid gap-4 sm:grid-cols-2">
    <div class="space-y-2">
      <Label for="operational-message-start">
        {m.operational_messages_col_start()}
        <span class="text-destructive" aria-hidden="true">*</span>
        <span class="sr-only">{m.field_required()}</span>
      </Label>
      <Input
        id="operational-message-start"
        type="datetime-local"
        bind:value={startsAt}
        required
        aria-invalid={errors.startsAt ? "true" : undefined}
        aria-describedby={errors.startsAt ? "operational-message-start-error" : undefined}
      />
      {#if errors.startsAt}
        <p id="operational-message-start-error" class="text-destructive text-sm">
          {errors.startsAt}
        </p>
      {/if}
    </div>

    <div class="space-y-2">
      <Label for="operational-message-end">
        {m.operational_messages_col_end()}
        {#if !noEnd}
          <span class="text-destructive" aria-hidden="true">*</span>
          <span class="sr-only">{m.field_required()}</span>
        {/if}
      </Label>
      <Input
        id="operational-message-end"
        type="datetime-local"
        bind:value={endsAt}
        required={!noEnd}
        disabled={noEnd}
        min={startsAt || undefined}
        aria-invalid={errors.endsAt ? "true" : undefined}
        aria-describedby={errors.endsAt ? "operational-message-end-error" : undefined}
      />
      {#if errors.endsAt}
        <p id="operational-message-end-error" class="text-destructive text-sm">
          {errors.endsAt}
        </p>
      {/if}
      <div class="flex items-center gap-2 pt-1">
        <Switch
          id="operational-message-no-end"
          checked={noEnd}
          onCheckedChange={setNoEnd}
          aria-describedby="operational-message-no-end-hint"
        />
        <Label for="operational-message-no-end">{m.operational_messages_no_end()}</Label>
      </div>
      <p id="operational-message-no-end-hint" class="text-muted text-xs">
        {m.operational_messages_no_end_hint()}
      </p>
    </div>
  </div>

  <div class="space-y-1">
    <div class="flex items-center gap-2">
      <Switch
        id="operational-message-public"
        checked={showInPublic}
        onCheckedChange={(checked) => (showInPublic = checked)}
        aria-describedby="operational-message-public-hint"
      />
      <Label for="operational-message-public">{m.operational_messages_show_in_public()}</Label>
    </div>
    <p id="operational-message-public-hint" class="text-muted text-xs">
      {m.operational_messages_show_in_public_hint()}
    </p>
  </div>

  {#if saveError}
    <p class="text-destructive text-sm" role="alert">{saveError}</p>
  {/if}

  <div class="flex justify-end gap-2 pt-2">
    <Button type="button" variant="outline" onclick={onCancel} disabled={saving}>
      {m.cancel()}
    </Button>
    <Button type="submit" disabled={saving}>
      {saving ? m.saving() : submitLabel}
    </Button>
  </div>
</form>
