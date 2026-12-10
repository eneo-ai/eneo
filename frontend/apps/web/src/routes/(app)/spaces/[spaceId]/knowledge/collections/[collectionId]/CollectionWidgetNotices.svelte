<script lang="ts">
  import type { PageData } from "./$types";
  import { m } from "$lib/paraglide/messages";

  let {
    collection
  }: {
    collection: Pick<
      PageData["collection"],
      "serves_active_widget" | "widget_exposure" | "exposed_on_publication"
    >;
  } = $props();
</script>

{#if collection.serves_active_widget}
  <p class="text-secondary mb-4 text-sm">{m.widget_specialist_collection_notice()}</p>
{:else if collection.widget_exposure === "unavailable"}
  <p class="text-secondary mb-4 text-sm">{m.widget_link_unavailable()}</p>
{:else if collection.widget_exposure === "unknown"}
  <p class="text-secondary mb-4 text-sm">{m.widget_link_unknown()}</p>
{/if}
{#if collection.exposed_on_publication}
  <p class="text-secondary mb-4 text-sm">{m.widget_specialist_collection_on_publication()}</p>
{/if}
