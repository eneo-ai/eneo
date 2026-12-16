<!--
    Copyright (c) 2024 Sundsvalls Kommun
-->

<script lang="ts">
  import { getEneo } from "$lib/core/Eneo";
  import CodeBlock from "$lib/components/CodeBlock.svelte";
  import CopyButton from "$lib/components/CopyButton.svelte";
  import { Button, buttonVariants } from "$lib/components/ui/button/index.js";
  import * as Dialog from "$lib/components/ui/dialog/index.js";
  import { dialogLayout } from "$lib/components/dialogLayout.js";
  import { m } from "$lib/paraglide/messages";
  import { EneoError } from "@eneo/eneo-js";

  type InsightMessage = {
    id?: string;
    question?: string;
    answer?: string;
    created_at?: string;
    updated_at?: string;
    session_id?: string;
    [key: string]: unknown;
  };

  export let message: InsightMessage;

  const eneo = getEneo();

  let loggingDetails = "";
  // The question was not logged, or retention emptied its log.
  let noLog = false;

  let loadingLog = false;
  async function loadLog() {
    if (!loggingDetails && !noLog) {
      loadingLog = true;
      try {
        const loaded = message.id ? await eneo.logging.get({ id: message.id }) : message;
        loggingDetails = JSON.stringify(loaded, null, 2);
      } catch (e: unknown) {
        if (e instanceof EneoError && e.status === 400) {
          noLog = true;
        } else {
          loggingDetails = JSON.stringify(message, null, 2);
        }
      }
      loadingLog = false;
    }
    return true;
  }

  let isOpen = false;

  let pressedAt = { x: 0, y: 0 };

  function handleTriggerClick(event: MouseEvent) {
    // Marking the question with the mouse ends in a click: keep the text marked, open nothing
    const wasDragged =
      event.detail > 0 &&
      Math.hypot(event.clientX - pressedAt.x, event.clientY - pressedAt.y) > 4 &&
      getSelection()?.isCollapsed === false;
    if (wasDragged) {
      event.preventDefault();
      return;
    }
    void loadLog();
  }
</script>

<Dialog.Root bind:open={isOpen}>
  <Dialog.Trigger
    onpointerdown={(event) => (pressedAt = { x: event.clientX, y: event.clientY })}
    onclick={handleTriggerClick}
  >
    {#snippet child({ props })}
      <Button
        {...props}
        variant="ghost"
        class="-ml-1.5 h-auto justify-start px-0 text-left whitespace-normal select-text"
      >
        <!-- The padding sits on the text, not the button: marking cannot start in a button's padding -->
        <span class="px-2.5 py-1">
          {message.question === "" ? m.untitled() : message.question}
        </span>
      </Button>
    {/snippet}
  </Dialog.Trigger>
  <Dialog.Content class={dialogLayout.content("medium")} closeLabel={m.close()}>
    <Dialog.Header class={dialogLayout.header}>
      <Dialog.Title>{m.details_for({ question: message.question || m.untitled() })}</Dialog.Title>
      <Dialog.Description class="sr-only"
        >{m.insights_details_for_message({ id: message.id ?? "" })}</Dialog.Description
      >
    </Dialog.Header>
    <div class={dialogLayout.body}>
      {#if loadingLog}
        {m.loading()}
      {:else}
        <div class="border-default bg-secondary mb-4 rounded-md border px-3 py-2 text-sm">
          <div><strong>{m.question()}:</strong> {message.question || m.untitled()}</div>
          {#if message.created_at}
            <div class="text-secondary"><strong>{m.created()}:</strong> {message.created_at}</div>
          {/if}
          {#if message.session_id}
            <div class="text-secondary">
              <strong>{m.insights_session_id()}</strong>
              {message.session_id}
            </div>
          {/if}
        </div>
        {#if noLog}
          <p class="text-secondary text-sm">{m.insights_question_no_log()}</p>
        {:else}
          <div class="mb-3 flex justify-end">
            <CopyButton text={loggingDetails} label={m.copy()} showLabel variant="outline" />
          </div>
          <CodeBlock source={loggingDetails} class="max-h-[60vh]" />
        {/if}
      {/if}
    </div>
    <Dialog.Footer class={dialogLayout.footer}>
      <Dialog.Close class={buttonVariants()}>{m.done()}</Dialog.Close>
    </Dialog.Footer>
  </Dialog.Content>
</Dialog.Root>
