<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import { getEneo } from "$lib/core/Eneo";
  import type { OperationalMessageBanner } from "../operationalMessageForm";
  import OperationalMessageBanners from "./OperationalMessageBanners.svelte";

  type Props = {
    /** The assistant being used; shows the messages for it, its space and its model. */
    assistantId: string;
  };

  const { assistantId }: Props = $props();

  const eneo = getEneo();

  let messages = $state<OperationalMessageBanner[]>([]);

  $effect(() => {
    const id = assistantId;
    let current = true;
    eneo.client
      .fetch("/api/v1/operational-messages/active/", {
        method: "get",
        params: { query: { assistant_id: id } }
      })
      .then((response) => {
        if (current) messages = response.items;
      })
      // Non-essential: without them the chat shows no targeted messages.
      .catch(() => {
        if (current) messages = [];
      });
    return () => {
      current = false;
    };
  });
</script>

{#if messages.length > 0}
  <div class="shrink-0 px-4 pt-3 md:px-8">
    <OperationalMessageBanners {messages} />
  </div>
{/if}
