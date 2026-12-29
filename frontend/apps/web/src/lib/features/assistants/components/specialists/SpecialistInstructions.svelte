<script lang="ts">
  import type { Eneo } from "@eneo/eneo-js";
  import { IconChevronDown } from "@eneo/icons/chevron-down";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Collapsible from "$lib/components/ui/collapsible/index.js";
  import { m } from "$lib/paraglide/messages";

  type LoadInstructions = Eneo["assistants"]["getSpecialistInstructions"];
  let { loadInstructions }: { loadInstructions: LoadInstructions } = $props();
  let request = $state<ReturnType<LoadInstructions>>();

  function onInstructionsOpen(open: boolean) {
    if (open) request ??= loadInstructions();
  }
</script>

{#snippet instruction(heading: string, text: string)}
  <div class="py-4 sm:py-5">
    <dt class="leading-snug font-semibold">{heading}</dt>
    <dd lang="en" class="mt-2 leading-relaxed">{text}</dd>
  </div>
{/snippet}

<Collapsible.Root
  class="border-default text-default mt-4 rounded-lg border text-base wrap-anywhere"
>
  <Collapsible.Trigger
    type="button"
    class="hover:bg-hover-dimmer focus-visible:outline-accent-stronger group flex min-h-12 w-full items-center justify-between gap-3 rounded-lg px-4 py-3.5 text-left leading-snug font-medium focus-visible:outline-2 focus-visible:outline-offset-2 sm:px-5"
  >
    {m.specialists_how_it_works()}
    <IconChevronDown size="sm" class="shrink-0 group-data-[state=open]:rotate-180" />
  </Collapsible.Trigger>
  <Collapsible.Content class="px-4 sm:px-5">
    <div class="space-y-3 pt-1 pb-4 leading-relaxed">
      <p>{m.specialists_how_it_works_text()}</p>
      <p>{m.specialists_conflicting_sources()}</p>
    </div>
    <Collapsible.Root onOpenChange={onInstructionsOpen} class="border-default border-t">
      <Collapsible.Trigger
        type="button"
        class="focus-visible:outline-accent-stronger group flex min-h-12 w-full items-center gap-2 rounded-sm py-3.5 text-left leading-snug font-medium hover:underline focus-visible:outline-2 focus-visible:outline-offset-2"
      >
        <IconChevronDown size="sm" class="shrink-0 -rotate-90 group-data-[state=open]:rotate-0" />
        {m.specialists_exact_instructions()}
      </Collapsible.Trigger>
      <Collapsible.Content class="pb-4 sm:pb-5">
        <p class="text-secondary mb-4 leading-relaxed">{m.specialists_instructions_scope()}</p>
        {#if request}
          {#await request}
            <p role="status">{m.loading()}</p>
          {:then instructions}
            <dl class="bg-secondary divide-default divide-y rounded-md px-4 sm:px-5">
              {@render instruction(m.specialists_consult_instruction(), instructions.consultation)}
              {@render instruction(m.specialists_read_instruction(), instructions.source_reading)}
              {@render instruction(m.specialists_reply_instruction(), instructions.specialist)}
            </dl>
          {:catch}
            <p role="alert" class="text-destructive">{m.specialists_instructions_error()}</p>
            <Button
              type="button"
              class="mt-3 min-h-11"
              variant="outline"
              onclick={() => (request = loadInstructions())}
            >
              {m.retry()}
            </Button>
          {/await}
        {/if}
      </Collapsible.Content>
    </Collapsible.Root>
  </Collapsible.Content>
</Collapsible.Root>
