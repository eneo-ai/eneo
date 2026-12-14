<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { tick } from "svelte";
  import { IconAssistant } from "@eneo/icons/assistant";
  import { IconTrash } from "@eneo/icons/trash";
  import type { Assistant } from "@eneo/eneo-js";
  import { Button } from "$lib/components/ui/button/index.js";
  import { m } from "$lib/paraglide/messages";
  import SpecialistAddDialog from "./SpecialistAddDialog.svelte";
  import SpecialistEditDialog from "./SpecialistEditDialog.svelte";
  import { getSpacesManager } from "$lib/features/spaces/SpacesManager";

  import PublishingDialog from "$lib/features/publishing/components/PublishingDialog.svelte";
  import type { PublishableResourceEndpoints } from "$lib/features/publishing/Publisher";

  type Specialist = NonNullable<Assistant["specialists"]>[number];
  type Props = {
    specialists: NonNullable<Assistant["specialists"]>;
    /** Assistants that can never be specialists here, such as the assistant itself. */
    excludeIds?: string[];
    supportsTools?: boolean;
    publishing?: PublishableResourceEndpoints;
  };

  let {
    specialists = $bindable([]),
    excludeIds = [],
    supportsTools = false,
    publishing
  }: Props = $props();

  const {
    state: { currentSpace }
  } = getSpacesManager();

  const availableSpecialists: Specialist[] = $derived.by(() => {
    return $currentSpace.applications.assistants
      .filter(
        ({ id }) => !excludeIds.includes(id) && !specialists.some(({ id: _id }) => id === _id)
      )
      .map(({ name, id, description }) => {
        return {
          id,
          handle: name,
          default_description: description ?? null,
          user_description: null
        };
      });
  });

  const draftSpecialists = $derived(
    $currentSpace.personal
      ? []
      : $currentSpace.applications.assistants.filter(
          (assistant) =>
            assistant.published === false && specialists.some(({ id }) => id === assistant.id)
        )
  );

  function updateSpecialist(updated: Specialist) {
    specialists = specialists.map((current) => (current.id === updated.id ? updated : current));
  }

  function addSpecialist(specialist: Specialist) {
    // Reassign so the bound editor store sees the change.
    specialists = [...specialists, specialist];
  }

  let list = $state<HTMLUListElement>();

  async function removeSpecialist(specialist: { id: string }, index: number) {
    specialists = specialists.filter(({ id }) => id !== specialist.id);
    // The focused button left with its row: keep keyboard users in the list.
    await tick();
    const removeButtons = list?.querySelectorAll<HTMLElement>("[data-remove-specialist]") ?? [];
    const next =
      removeButtons[Math.min(index, removeButtons.length - 1)] ??
      list?.parentElement?.querySelector<HTMLElement>("[data-add-specialist]");
    next?.focus();
  }
</script>

{#if draftSpecialists.length}
  <p role="status" class="text-warning-stronger mb-2 text-sm">
    {#if supportsTools && draftSpecialists.length === specialists.length}
      {m.specialists_all_drafts_warning()}
    {:else}
      {m.specialists_drafts_notice({ count: draftSpecialists.length, total: specialists.length })}
    {/if}
  </p>
{/if}

<ul bind:this={list} class="flex flex-col" aria-label={m.specialists()}>
  {#each specialists as specialist, index (specialist.id)}
    {@const draft = draftSpecialists.find(({ id }) => id === specialist.id)}
    <li class="item">
      <IconAssistant></IconAssistant>
      <span class="truncate px-2">
        {specialist.handle}
      </span>
      {#if draft}
        <span class="text-muted text-sm">{m.draft()}</span>
        {#if publishing && draft.permissions?.includes("publish")}
          <PublishingDialog
            resource={draft}
            endpoints={publishing}
            resourceKind="assistant"
            includeTrigger
            awaitUpdate
          />
        {/if}
      {/if}
      <div class="flex-grow"></div>
      <SpecialistEditDialog {specialist} {updateSpecialist}></SpecialistEditDialog>
      <Button
        variant="destructive"
        size="icon"
        aria-label={`${m.remove_specialist()} ${specialist.handle}`}
        data-remove-specialist
        onclick={() => removeSpecialist(specialist, index)}><IconTrash /></Button
      >
    </li>
  {/each}
</ul>

<div class="h-2"></div>

<SpecialistAddDialog {addSpecialist} {availableSpecialists}></SpecialistAddDialog>

<style lang="postcss">
  @reference "@eneo/ui/styles";
  .item {
    @apply border-default bg-primary hover:bg-hover-dimmer flex h-16 w-full items-center gap-2 border-b px-4;
  }
</style>
