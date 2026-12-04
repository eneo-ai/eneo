<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { tick } from "svelte";
  import { IconAssistant } from "@eneo/icons/assistant";
  import { IconTrash } from "@eneo/icons/trash";
  import type { Assistant } from "@eneo/eneo-js";
  import { Badge } from "$lib/components/ui/badge/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import { m } from "$lib/paraglide/messages";
  import { availabilityNotice } from "$lib/features/assistants/specialists/specialistNotices";
  import SpecialistAddDialog from "./SpecialistAddDialog.svelte";
  import SpecialistEditDialog from "./SpecialistEditDialog.svelte";
  import { getSpacesManager } from "$lib/features/spaces/SpacesManager";
  import {
    specialistAvailability,
    isDraftSpecialist
  } from "@eneo/eneo-js/assistants/specialist-publication";

  type Specialist = NonNullable<Assistant["specialists"]>[number];
  type Props = {
    specialists: NonNullable<Assistant["specialists"]>;
    /** Assistants that can never be specialists here, such as the assistant itself. */
    excludeIds?: string[];
    /** The orchestrator; once it is published, viewers miss its draft specialists. */
    assistant?: { id: string; name: string };
    /** Whether the orchestrator's model consults specialists at all. */
    consults?: boolean;
    /** The specialist or model settings shown in the editor still need to be saved. */
    preview?: boolean;
  };

  let {
    specialists = $bindable([]),
    excludeIds = [],
    assistant,
    consults = false,
    preview = false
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

  const isDraft = (id: string) => consults && isDraftSpecialist(id, $currentSpace);

  // The space list is refreshed after every publish, so it is also the source
  // for the orchestrator's own status.
  const orchestratorPublished = $derived(
    $currentSpace.applications.assistants.find(({ id }) => id === assistant?.id)?.published === true
  );
  const notice = $derived(
    orchestratorPublished && assistant
      ? availabilityNotice(
          specialistAvailability(
            specialists.map(({ id }) => id),
            $currentSpace,
            consults
          ),
          assistant.name,
          preview
        )
      : undefined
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

<ul bind:this={list} class="flex flex-col" aria-label={m.specialists()}>
  {#each specialists as specialist, index (specialist.id)}
    <li class="item">
      <IconAssistant></IconAssistant>
      <span class="truncate px-2">
        {specialist.handle}
      </span>
      {#if isDraft(specialist.id)}
        <Badge variant="outline">{m.draft()}</Badge>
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

<!-- Kept mounted so a screen reader announces a notice that appears after adding a draft. -->
<div role="status">
  {#if notice}
    <p class="bg-warning-dimmer text-warning-stronger mt-2 rounded-lg px-3 py-2 text-sm">
      {notice}
    </p>
  {/if}
</div>

<div class="h-2"></div>

<SpecialistAddDialog {addSpecialist} {availableSpecialists} {isDraft}></SpecialistAddDialog>

<style lang="postcss">
  @reference "@eneo/ui/styles";
  .item {
    @apply border-default bg-primary hover:bg-hover-dimmer flex h-16 w-full items-center gap-2 border-b px-4;
  }
</style>
