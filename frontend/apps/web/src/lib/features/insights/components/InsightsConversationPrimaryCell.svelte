<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<!-- Needs to be a svelte 4 component for compatibility reasons with the table -->

<script lang="ts">
  import type { ConversationSparse } from "@eneo/eneo-js";
  import { getInsightsService } from "../InsightsService.svelte";
  import MarkableButton from "./MarkableButton.svelte";
  import { m } from "$lib/paraglide/messages";

  const insights = getInsightsService();
  export let conversation: ConversationSparse;
  let isSelected = false;
  $: isSelected = insights.previewedConversation?.id === conversation.id;
</script>

<div class="flex w-full items-center justify-start">
  <div
    class="bg-accent-dimmer absolute inset-0 z-[-1] hidden mix-blend-multiply"
    class:hidden={!isSelected}
  ></div>

  <MarkableButton
    text={conversation.name || m.chat_history_untitled()}
    textClass="truncate py-1.5"
    onclick={() => insights.loadConversationPreview(conversation)}
    data-selected={isSelected}
    aria-pressed={isSelected}
  />
</div>
