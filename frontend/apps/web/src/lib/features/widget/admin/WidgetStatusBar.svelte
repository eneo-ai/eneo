<!--
  Lifecycle of one widget: status, save state, why it cannot be activated
  yet (or, once active, what keeps it from serving properly), and the
  publication actions. Any editor can pause, only admins can archive.
-->
<script lang="ts">
  import { isWidgetPaused } from "@eneo/eneo-js/widgets/publication";
  import { restoreWidgetFocus } from "./restoreWidgetFocus";
  import { tick } from "svelte";
  import WidgetPublicationDialog from "./WidgetPublicationDialog.svelte";
  import WidgetStatusBadge from "./WidgetStatusBadge.svelte";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Tooltip from "$lib/components/ui/tooltip/index.js";
  import { createAsyncState } from "$lib/core/helpers/createAsyncState.svelte";
  import { toastError } from "$lib/core/errors";
  import { m } from "$lib/paraglide/messages";
  import { blockerLabel } from "./blockers";
  import type { Widget } from "@eneo/eneo-js";
  import WidgetActivation from "./WidgetActivation.svelte";
  import { widgetErrorMessage } from "./errors";
  import type { WidgetAutosave } from "./widgetAutosave.svelte";

  type Props = {
    autosave: WidgetAutosave;
    isAdmin: boolean;
    canPublish: boolean;
    onActivate: (reviewed: Widget) => Promise<void>;
    latest: () => Promise<Widget>;
    onPause: () => Promise<void>;
    onArchive: () => Promise<void>;
    onReload: () => Promise<void>;
  };

  let { autosave, isAdmin, canPublish, latest, onActivate, onPause, onArchive, onReload }: Props =
    $props();

  const widget = $derived(autosave.widget);
  const blockers = $derived(widget.activation_blockers);
  const refusals = $derived([...new Set(Object.values(autosave.refusals))]);
  const canActivate = $derived(canPublish && !autosave.unsaved && blockers.length === 0);
  let archiveOpen = $state(false);
  let heading = $state<HTMLElement>();
  const pressed = () => {
    const active = document.activeElement;
    return active instanceof HTMLElement && active !== document.body ? active : null;
  };

  let review = $state.raw<Widget | null>(null);
  async function activate() {
    const reviewed = review;
    await autosave.flush();
    if (!reviewed || !canActivate) return;
    await onActivate(reviewed);
    await tick();
    heading?.focus();
  }
  const pause = createAsyncState(async () => {
    try {
      await onPause();
    } catch (error) {
      toastError(error, m.widget_admin_could_not_pause());
    }
  });
  async function startPause() {
    const button = pressed();
    await pause();
    await restoreWidgetFocus(button, () => heading);
  }
  const archive = createAsyncState(async () => {
    try {
      await onArchive();
      archiveOpen = false;
    } catch (error) {
      toastError(error, m.widget_admin_could_not_archive());
    }
  });

  const saveLabel = $derived.by(() => {
    switch (autosave.status) {
      case "saving":
        return m.widget_admin_saving();
      case "saved":
        return m.widget_admin_saved();
      case "error":
        return m.widget_admin_save_failed();
      case "refused":
        return m.widget_admin_save_refused();
      case "conflict":
        // A lock published underneath the editor reads differently from
        // another person's edit; both end in a reload.
        return widgetErrorMessage(autosave.error) ?? m.widget_admin_save_conflict();
      default:
        return "";
    }
  });

  const activateTooltip = $derived(
    !canPublish
      ? m.widget_admin_activate_admin_only()
      : blockers.length > 0
        ? m.widget_admin_activate_blocked()
        : null
  );
  // The tooltip never opens on touch, so the reason is also written out below.
  const adminOnlyNote = $derived(
    autosave.unsaved || canPublish || blockers.length > 0
      ? null
      : widget.status === "draft"
        ? m.widget_admin_ready_for_admin()
        : isWidgetPaused(widget.status)
          ? m.widget_admin_resume_admin_only()
          : null
  );
  const externalToolsNote = $derived(
    canPublish &&
      blockers.length === 0 &&
      (widget.status === "draft" || isWidgetPaused(widget.status))
      ? widget.access_review?.approval_required
        ? m.widget_admin_external_tools_note()
        : `${m.widget_admin_visitor_access_specialists()} ${m.widget_admin_external_tools_note()}`
      : null
  );
  const activateReasonId = $derived(
    blockers.length > 0
      ? "widget-status-blockers"
      : autosave.unsaved
        ? "widget-status-edits"
        : adminOnlyNote
          ? "widget-status-admin-only"
          : externalToolsNote
            ? "widget-status-external-tools"
            : null
  );
</script>

<section
  aria-labelledby="widget-status-title"
  class="border-default bg-primary flex flex-col gap-3 rounded-xl border p-4"
>
  <div class="flex flex-wrap items-center justify-between gap-3">
    <div class="flex flex-wrap items-center gap-3">
      <h2
        id="widget-status-title"
        tabindex="-1"
        bind:this={heading}
        class="text-base font-semibold"
      >
        {m.widget_admin_status()}
      </h2>
      <WidgetStatusBadge status={widget.status} />
      <span class="text-secondary text-sm" aria-live="polite" aria-atomic="true">
        {saveLabel}
        {#if autosave.status === "error"}
          <Button
            variant="link"
            class="text-accent-stronger whitespace-normal"
            size="sm"
            onclick={() => autosave.retry()}>{m.widget_admin_retry_save()}</Button
          >
        {/if}
        {#if autosave.status === "conflict"}
          <Button
            variant="link"
            class="text-accent-stronger whitespace-normal"
            size="sm"
            onclick={async () => {
              try {
                await onReload();
              } catch (error) {
                toastError(error);
              }
            }}>{m.widget_admin_reload_discard()}</Button
          >
        {/if}
      </span>
    </div>

    <div class="flex flex-wrap items-center gap-2">
      {#if widget.status === "active"}
        <Button
          variant="outline"
          aria-describedby={isAdmin ? "widget-admin-pause-note" : undefined}
          onclick={startPause}
          disabled={pause.isLoading}>{m.widget_admin_pause()}</Button
        >
      {:else if widget.status !== "archived"}
        {#if activateTooltip}
          <Tooltip.Root>
            <Tooltip.Trigger>
              {#snippet child({ props })}
                <Button
                  {...props}
                  variant="default"
                  aria-disabled="true"
                  aria-describedby={[props["aria-describedby"], activateReasonId]
                    .filter(Boolean)
                    .join(" ") || undefined}
                  class="opacity-50"
                >
                  {isWidgetPaused(widget.status)
                    ? m.widget_admin_resume()
                    : m.widget_admin_activate()}
                </Button>
              {/snippet}
            </Tooltip.Trigger>
            <Tooltip.Content>{activateTooltip}</Tooltip.Content>
          </Tooltip.Root>
        {:else}
          <Button
            variant="default"
            onclick={(event) => {
              // Give the dialog a return target even when Safari clicks without focusing.
              event.currentTarget.focus({ preventScroll: true });
              review = widget;
            }}
            disabled={!canActivate}
            aria-describedby={activateReasonId ?? undefined}
          >
            {isWidgetPaused(widget.status) ? m.widget_admin_resume() : m.widget_admin_activate()}
          </Button>
        {/if}
      {/if}
      {#if isAdmin && widget.status !== "archived"}
        <Button
          variant="destructive"
          class="text-primary"
          onclick={(event) => {
            event.currentTarget.focus({ preventScroll: true });
            archiveOpen = true;
          }}>{m.widget_admin_archive()}</Button
        >
      {/if}
    </div>
  </div>

  {#if refusals.length > 0}
    <div class="bg-negative-dimmer text-negative-stronger rounded-lg px-3 py-2 text-sm">
      <p class="font-medium">{m.widget_admin_refusals_title()}</p>
      <ul class="mt-1 list-disc pl-5">
        {#each refusals as message (message)}
          <li>{message}</li>
        {/each}
      </ul>
    </div>
  {/if}
  {#if isAdmin && widget.status === "active"}
    <p id="widget-admin-pause-note" class="text-secondary text-sm">
      {m.widget_admin_pause_restriction()}
    </p>
  {/if}
  {#if blockers.length > 0}
    <div
      id="widget-status-blockers"
      class="bg-warning-dimmer text-warning-stronger rounded-lg px-3 py-2 text-sm"
    >
      <p class="font-medium">
        {widget.status === "active"
          ? m.widget_admin_active_issues_title()
          : m.widget_admin_blockers_title()}
      </p>
      <ul class="mt-1 list-disc pl-5">
        {#each blockers as blocker (blocker)}
          <li>{blockerLabel(blocker)}</li>
        {/each}
      </ul>
    </div>
  {:else if autosave.unsaved && (widget.status === "draft" || isWidgetPaused(widget.status))}
    <p id="widget-status-edits" class="text-secondary text-sm">{m.widget_admin_finish_edits()}</p>
  {:else if adminOnlyNote}
    <p id="widget-status-admin-only" class="text-secondary text-sm">{adminOnlyNote}</p>
  {:else if externalToolsNote}
    <p id="widget-status-external-tools" class="text-secondary text-sm">{externalToolsNote}</p>
  {/if}
</section>

{#if review}
  <WidgetActivation
    widget={review}
    confirm={activate}
    close={() => {
      review = null;
    }}
    reload={onReload}
    {latest}
  />
{/if}

<WidgetPublicationDialog
  open={archiveOpen}
  title={m.widget_admin_archive_title()}
  description={m.widget_admin_archive_description()}
  confirmLabel={m.widget_admin_archive()}
  loading={archive.isLoading}
  close={() => (archiveOpen = false)}
  confirm={() => void archive()}
  destructive
/>
