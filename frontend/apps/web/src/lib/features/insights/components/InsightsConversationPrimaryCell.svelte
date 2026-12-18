<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import type { ConversationSparse } from "@eneo/eneo-js";
  import { getInsightsService } from "../InsightsService.svelte";
  import MarkableButton from "./MarkableButton.svelte";
  import { m } from "$lib/paraglide/messages";

  let { conversation }: { conversation: ConversationSparse } = $props();

  const insights = getInsightsService();
  const isSelected = $derived(insights.previewedConversation?.id === conversation.id);
</script>

<div class="flex w-full items-center justify-start">
  <MarkableButton
    text={conversation.name || m.chat_history_untitled()}
    textClass="truncate py-1.5"
    onclick={() => insights.loadConversationPreview(conversation)}
    aria-pressed={isSelected}
  />
</div>
