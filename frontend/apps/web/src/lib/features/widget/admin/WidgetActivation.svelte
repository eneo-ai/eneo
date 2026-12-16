<script lang="ts">
  import type { Widget, WidgetOverviewItem } from "@eneo/eneo-js";
  import * as AlertDialog from "$lib/components/ui/alert-dialog/index.js";
  import { m } from "$lib/paraglide/messages";
  import { widgetErrorCode, widgetErrorMessage, toastWidgetError } from "./errors";
  import WidgetAccessReview from "./WidgetAccessReview.svelte";

  type Props = {
    widget: Widget | WidgetOverviewItem;
    confirm: () => Promise<void>;
    close: () => void;
    reload: () => Promise<void>;
    latest: () => Promise<Widget | WidgetOverviewItem | null>;
  };
  let { widget, confirm, close, reload, latest }: Props = $props();
  let changed = $state<string | null>(null);
  let current = $state<Widget | WidgetOverviewItem | null>(null);
  let loading = $state(false);

  // The submit button sits below the entire review. Bring the explanation
  // back into view and let focus announce it once.
  function focusChange(message: HTMLParagraphElement) {
    message.focus({ preventScroll: true });
    message.scrollIntoView({ block: "start" });
  }

  async function submit() {
    if (loading) return;
    loading = true;
    try {
      if (changed || !widget.access_review) await reload();
      else await confirm();
      close();
    } catch (error) {
      const code = widgetErrorCode(error);
      if (
        code === "widget_revision_conflict" ||
        code === "widget_policy_violation" ||
        code === "widget_serving_blocked"
      ) {
        changed =
          code === "widget_revision_conflict"
            ? m.widget_admin_review_changed()
            : (widgetErrorMessage(error) ?? m.widget_admin_review_changed());
        current = await latest().catch(() => null);
      } else {
        close();
        toastWidgetError(error, m.widget_admin_could_not_activate());
      }
    } finally {
      loading = false;
    }
  }
</script>

<AlertDialog.Root
  open
  onOpenChange={(open) => {
    if (!open && !loading) close();
  }}
>
  <AlertDialog.Content
    class="max-h-[85dvh] overflow-y-auto"
    escapeKeydownBehavior={loading ? "ignore" : "close"}
  >
    <AlertDialog.Header>
      <AlertDialog.Title>{m.widget_admin_review_title({ name: widget.name })}</AlertDialog.Title>
      <AlertDialog.Description
        >{m.widget_admin_visitor_access_description()}</AlertDialog.Description
      >
    </AlertDialog.Header>
    {#if changed}
      <p use:focusChange tabindex="-1" class="text-warning-stronger scroll-mt-1">{changed}</p>
      {#if current}
        <h3 class="font-medium">{m.widget_admin_review_current()}</h3>
        <WidgetAccessReview widget={current} />
      {/if}
      <h3 class="font-medium">{m.widget_admin_review_previous()}</h3>
    {/if}
    <WidgetAccessReview {widget} />
    <AlertDialog.Footer>
      <AlertDialog.Cancel disabled={loading}>{m.cancel()}</AlertDialog.Cancel>
      <AlertDialog.Action
        aria-busy={loading}
        aria-disabled={loading}
        class="aria-busy:cursor-wait aria-disabled:opacity-50"
        onclick={(event) => {
          event.preventDefault();
          void submit();
        }}
        >{changed || !widget.access_review
          ? m.widget_admin_review_reload()
          : m.widget_admin_review_confirm()}</AlertDialog.Action
      >
    </AlertDialog.Footer>
  </AlertDialog.Content>
</AlertDialog.Root>
