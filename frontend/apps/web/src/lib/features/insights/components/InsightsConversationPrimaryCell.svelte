<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<!-- Needs to be a svelte 4 component for compatibility reasons with the table -->

<script lang="ts">
  import type { ConversationSparse } from "@eneo/eneo-js";
  import { getInsightsService } from "../InsightsService.svelte";
  import { Button } from "$lib/components/ui/button/index.js";
  import { m } from "$lib/paraglide/messages";

  const insights = getInsightsService();
  export let conversation: ConversationSparse;
  let isSelected = false;
  $: isSelected = insights.previewedConversation?.id === conversation.id;
</script>

<div class="flex w-full items-center justify-start">
  <Button
    variant="ghost"
    onclick={() => insights.loadConversationPreview(conversation)}
    class="max-w-full px-0 select-text"
    data-selected={isSelected}
    aria-pressed={isSelected}
  >
    <div
      class="bg-accent-dimmer absolute inset-0 z-[-1] hidden mix-blend-multiply"
      class:hidden={!isSelected}
    ></div>

    <!-- The padding sits on the text, not the button: marking cannot start in a button's padding -->
    <span class="truncate px-2.5 py-1.5 overflow-ellipsis">
      {conversation.name || m.chat_history_untitled()}
    </span>
  </Button>
</div>
