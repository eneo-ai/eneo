<!-- Says that something could not be loaded, and loads it again. -->
<script lang="ts">
  import { tick } from "svelte";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import * as Alert from "$lib/components/ui/alert/index.js";
  import { Button } from "$lib/components/ui/button/index.js";
  import { m } from "$lib/paraglide/messages";
  import { cn } from "$lib/utils";

  let {
    message,
    loading = false,
    onretry
  }: {
    message: string;
    loading?: boolean;
    onretry: () => unknown;
  } = $props();

  let box = $state<HTMLElement | null>(null);
  /** Known once the person has been on the button. */
  let surroundings: HTMLElement | null | undefined;

  // The button goes away once it has loaded, and the focus with it.
  $effect(() => async () => {
    await tick();
    if (document.activeElement === document.body) surroundings?.focus({ preventScroll: true });
  });
</script>

<Alert.Root bind:ref={box} class="border-default">
  <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
    <div class="flex min-w-0 items-start gap-2">
      <CircleAlert class="text-negative-default mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <Alert.Description>{message}</Alert.Description>
    </div>
    <!-- Not disabled while it loads: that would take the keyboard's place in the page. -->
    <Button
      variant="outline"
      class="self-start aria-busy:cursor-wait aria-disabled:opacity-50 sm:self-auto"
      aria-disabled={loading}
      aria-busy={loading}
      onfocus={() => (surroundings = box?.parentElement?.closest("[tabindex]"))}
      onclick={() => loading || onretry()}
    >
      <RefreshCw data-icon="inline-start" class={cn(loading && "motion-safe:animate-spin")} />
      {m.retry()}
    </Button>
  </div>
</Alert.Root>
