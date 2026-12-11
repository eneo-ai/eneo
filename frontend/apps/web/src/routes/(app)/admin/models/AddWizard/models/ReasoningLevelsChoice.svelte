<!-- Copyright (c) 2026 Sundsvalls Kommun -->

<!--
  The reasoning levels of a model that is marked as reasoning: left to Eneo
  (discovered, or low/medium/high for a model it cannot look up) or set by
  hand, for a server whose levels Eneo cannot know. The boxes start as the
  levels the model has, and empty when Eneo knows none.
-->

<script lang="ts">
  import { m } from "$lib/paraglide/messages";
  import { Checkbox } from "$lib/components/ui/checkbox/index.js";
  import * as Field from "$lib/components/ui/field/index.js";
  import {
    getModelKwargOptionLabel,
    REASONING_EFFORT_LEVELS,
    type ReasoningEffortLevel
  } from "$lib/features/ai-models/ModelKwargCapabilities";
  import type { ModelDraftState } from "./draft";

  let {
    draft = $bindable()
  }: {
    draft: ModelDraftState;
  } = $props();

  const discovered = $derived(
    draft.knownReasoningLevels.length > 0
      ? m.model_reasoning_levels_auto_now({
          levels: draft.knownReasoningLevels.map(getModelKwargOptionLabel).join(", ")
        })
      : m.model_reasoning_levels_auto()
  );

  function setLevel(level: ReasoningEffortLevel, on: boolean) {
    draft.reasoningLevels = REASONING_EFFORT_LEVELS.filter((name) =>
      name === level ? on : draft.reasoningLevels.includes(name)
    );
  }
</script>

<div class="border-border flex flex-col gap-3 rounded-lg border p-3">
  <Field.Field orientation="horizontal" class="w-fit">
    <Checkbox
      id="cap-own-levels"
      bind:checked={draft.ownReasoningLevels}
      aria-describedby={draft.ownReasoningLevels ? undefined : "cap-own-levels-help"}
    />
    <Field.Label for="cap-own-levels">{m.model_reasoning_levels_own()}</Field.Label>
  </Field.Field>

  {#if draft.ownReasoningLevels}
    <Field.Set class="gap-3" aria-describedby="cap-levels-help">
      <Field.Legend variant="label" class="mb-0">{m.model_reasoning_levels_label()}</Field.Legend>
      <Field.Description id="cap-levels-help" class="-mt-2">
        {draft.reasoningLevels.length > 0
          ? m.model_reasoning_levels_hint()
          : m.model_reasoning_levels_none()}
      </Field.Description>
      <div class="flex flex-wrap items-center gap-x-6 gap-y-3">
        {#each REASONING_EFFORT_LEVELS as level (level)}
          <Field.Field orientation="horizontal" class="w-fit">
            <Checkbox
              id="cap-level-{level}"
              checked={draft.reasoningLevels.includes(level)}
              onCheckedChange={(on) => setLevel(level, on === true)}
            />
            <Field.Label for="cap-level-{level}" class="flex items-baseline gap-1.5">
              {getModelKwargOptionLabel(level)}
              <code class="text-muted-foreground text-xs">{level}</code>
            </Field.Label>
          </Field.Field>
        {/each}
      </div>
    </Field.Set>
  {:else}
    <Field.Description id="cap-own-levels-help">{discovered}</Field.Description>
  {/if}
</div>
