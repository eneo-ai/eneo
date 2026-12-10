<!--
    Copyright (c) 2026 Sundsvalls Kommun
-->

<script lang="ts">
  import Info from "@lucide/svelte/icons/info";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import { m } from "$lib/paraglide/messages";
  import type { OperationalMessageBanner } from "../operationalMessageForm";

  type Props = {
    /** Active messages in display order (the API puts warnings first). */
    messages: OperationalMessageBanner[] | null | undefined;
  };

  const { messages }: Props = $props();
</script>

{#if messages && messages.length > 0}
  <div class="relative z-10 mb-2 flex flex-col gap-2" data-testid="operational-messages">
    {#each messages as item (item.id)}
      {@const warning = item.severity === "warning"}
      <div
        role={warning ? "alert" : "status"}
        class={[
          "flex items-start gap-3 rounded-lg border px-4 py-3 text-sm",
          warning
            ? "border-warning-default bg-warning-dimmer text-warning-stronger"
            : "border-accent-default bg-accent-dimmer text-primary"
        ]}
      >
        {#if warning}
          <TriangleAlert class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
        {:else}
          <Info class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
        {/if}
        <p class="min-w-0 break-words whitespace-pre-line">
          <span class="sr-only"
            >{warning
              ? m.operational_messages_severity_warning()
              : m.operational_messages_severity_info()}:
          </span>{item.message}
        </p>
      </div>
    {/each}
  </div>
{/if}
