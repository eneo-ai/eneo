<script lang="ts">
  import type { Widget, WidgetOverviewItem } from "@eneo/eneo-js";
  import WidgetPublicationDialog from "./WidgetPublicationDialog.svelte";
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

<WidgetPublicationDialog
  open
  title={m.widget_admin_review_title({ name: widget.name })}
  description={m.widget_admin_visitor_access_description()}
  confirmLabel={changed || !widget.access_review
    ? m.widget_admin_review_reload()
    : m.widget_admin_review_confirm()}
  {loading}
  {close}
  confirm={() => void submit()}
>
  {#if changed}
    <p
      use:focusChange
      tabindex="-1"
      class="text-warning-stronger bg-warning-dimmer scroll-mt-1 focus-visible:outline-2 focus-visible:outline-offset-2 rounded-lg px-3 py-2 text-sm"
    >
      {changed}
    </p>
    {#if current}
      <h3 class="font-medium">{m.widget_admin_review_current()}</h3>
      <WidgetAccessReview
        widget={current}
        heading="h4"
        previousBudget={widget.access_review?.daily_token_budget}
      />
    {/if}
    <details class="border-default border-t pt-2">
      <summary class="pointer-coarse:min-h-11 mb-2 cursor-pointer py-2 text-sm font-medium"
        >{m.widget_admin_review_previous()}</summary
      >
      <WidgetAccessReview {widget} />
    </details>
  {:else}
    <WidgetAccessReview {widget} />
  {/if}
</WidgetPublicationDialog>
