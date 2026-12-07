<script lang="ts">
  import ExternalLink from "@lucide/svelte/icons/external-link";
  import Info from "@lucide/svelte/icons/info";
  import * as Alert from "$lib/components/ui/alert/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import { docsUrl } from "$lib/core/docs";
  import { m } from "$lib/paraglide/messages";
  import { getLocale } from "$lib/paraglide/runtime";

  /**
   * Group chats keep working, but assistants with specialists are where new
   * features go. `banner` is the whole notice (editor, create dialog); `line`
   * is one sentence for a group chat's conversation.
   */
  let {
    variant = "banner",
    class: className = ""
  }: {
    variant?: "banner" | "line";
    class?: string;
  } = $props();

  const guideHref = $derived(docsUrl("guides/assistant-specialists", getLocale()));
</script>

{#snippet guideLink()}
  <Button
    href={guideHref}
    target="_blank"
    rel="noreferrer"
    variant="link"
    class="h-auto p-0 align-baseline underline"
  >
    {m.group_chat_deprecation_link()}
    <ExternalLink data-icon="inline-end" aria-hidden="true" />
  </Button>
{/snippet}

{#if variant === "line"}
  <p class={["text-secondary text-center text-sm", className]}>
    {m.group_chat_deprecation_line()}
    {@render guideLink()}
  </p>
{:else}
  <!-- A note, not an alert: it describes a lasting state and must not be
       announced or take focus when the page opens. -->
  <Alert.Root role="note" class={className}>
    <Info aria-hidden="true" />
    <Alert.Title>{m.group_chat_deprecation_title()}</Alert.Title>
    <Alert.Description>
      {m.group_chat_deprecation_body()}
      {@render guideLink()}
    </Alert.Description>
  </Alert.Root>
{/if}
