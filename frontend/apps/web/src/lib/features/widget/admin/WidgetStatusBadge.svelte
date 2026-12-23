<script lang="ts">
  import { isWidgetPaused } from "@eneo/eneo-js/widgets/publication";
  import type { Widget } from "@eneo/eneo-js";
  import { Badge } from "$lib/components/ui/badge/index.js";
  import { m } from "$lib/paraglide/messages";

  let { status }: { status: Widget["status"] } = $props();
</script>

{#if status === "active"}
  <Badge>{m.widget_admin_status_active()}</Badge>
{:else if isWidgetPaused(status)}
  <Badge variant="outline" class="bg-warning-dimmer text-warning-stronger"
    >{status === "paused_by_admin"
      ? m.widget_admin_status_paused_by_admin()
      : m.widget_admin_status_paused()}</Badge
  >
{:else}
  <Badge variant="outline"
    >{status === "archived"
      ? m.widget_admin_status_archived()
      : m.widget_admin_status_draft()}</Badge
  >
{/if}
