<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { onMount } from "svelte";
  import { getEneo } from "$lib/core/Eneo";
  import { getErrorMessage } from "$lib/core/errors";
  import { m } from "$lib/paraglide/messages";
  import type {
    OperationalMessageAdmin,
    OperationalMessageWrite,
    TargetOption
  } from "../operationalMessageForm";
  import OperationalMessagesManager from "./OperationalMessagesManager.svelte";

  type Props = {
    spaceId: string;
    /** The space's assistants, which a message can target. */
    assistants: TargetOption[];
  };

  const { spaceId, assistants }: Props = $props();

  const eneo = getEneo();

  let messages = $state<OperationalMessageAdmin[]>([]);
  let loadError = $state<string | null>(null);

  async function load() {
    try {
      const response = await eneo.client.fetch("/api/v1/spaces/{space_id}/operational-messages/", {
        method: "get",
        params: { path: { space_id: spaceId } }
      });
      messages = response.items;
      loadError = null;
    } catch (error) {
      loadError = getErrorMessage(error, m.operational_messages_load_error());
    }
  }

  async function save(payload: OperationalMessageWrite, id: string | null) {
    const body = { "application/json": payload };
    if (id) {
      await eneo.client.fetch("/api/v1/spaces/{space_id}/operational-messages/{id}/", {
        method: "put",
        params: { path: { space_id: spaceId, id } },
        requestBody: body
      });
    } else {
      await eneo.client.fetch("/api/v1/spaces/{space_id}/operational-messages/", {
        method: "post",
        params: { path: { space_id: spaceId } },
        requestBody: body
      });
    }
    await load();
  }

  async function remove(id: string) {
    await eneo.client.fetch("/api/v1/spaces/{space_id}/operational-messages/{id}/", {
      method: "delete",
      params: { path: { space_id: spaceId, id } }
    });
    await load();
  }

  onMount(load);
</script>

<div class="w-full space-y-4">
  {#if loadError}
    <p class="text-destructive text-sm" role="alert">{loadError}</p>
  {:else}
    <OperationalMessagesManager
      {messages}
      targets={{ kind: "space", spaceId, assistants }}
      emptyTitle={m.operational_messages_space_empty()}
      emptyDescription={m.operational_messages_empty_desc()}
      {save}
      {remove}
    />
  {/if}
</div>
