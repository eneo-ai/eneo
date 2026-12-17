<script lang="ts">
  import type { Widget } from "@eneo/eneo-js";
  import { Badge } from "$lib/components/ui/badge/index.js";
  import { m } from "$lib/paraglide/messages";

  let { status }: { status: Widget["status"] } = $props();
</script>

{#if status === "active"}
  <Badge>{m.widget_admin_status_active()}</Badge>
{:else if status === "paused"}
  <Badge variant="outline" class="bg-warning-dimmer text-warning-stronger"
    >{m.widget_admin_status_paused()}</Badge
  >
{:else}
  <Badge variant="outline"
    >{status === "archived"
      ? m.widget_admin_status_archived()
      : m.widget_admin_status_draft()}</Badge
  >
{/if}
