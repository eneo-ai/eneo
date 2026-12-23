<!--
  The organisation's widgets at a glance, one card each: where it lives,
  whether it is serving visitors and how much it is used. Cards instead of a
  wide table so nothing needs to scroll sideways and each widget reads as a
  unit on any screen.
-->
<script lang="ts">
  import { isWidgetPaused } from "@eneo/eneo-js/widgets/publication";
  import type { Eneo, WidgetOverview, WidgetOverviewItem } from "@eneo/eneo-js";
  import { externalToolServers } from "@eneo/eneo-js/widgets/access-review";
  import WidgetAccessReview from "./WidgetAccessReview.svelte";
  import WidgetActivation from "./WidgetActivation.svelte";
  import { invalidateAll } from "$app/navigation";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import LockKeyhole from "@lucide/svelte/icons/lock-keyhole";
  import Pause from "@lucide/svelte/icons/pause";
  import Play from "@lucide/svelte/icons/play";
  import WidgetPublicationDialog from "./WidgetPublicationDialog.svelte";
  import { restoreWidgetFocus } from "./restoreWidgetFocus";
  import WidgetStatusBadge from "./WidgetStatusBadge.svelte";
  import { Button } from "$lib/components/ui/button/index.js";
  import * as Card from "$lib/components/ui/card/index.js";
  import { blockerLabel } from "./blockers";
  import { toastWidgetError } from "./errors";
  import { Switch } from "$lib/components/ui/switch/index.js";
  import { Label } from "$lib/components/ui/label/index.js";
  import { m } from "$lib/paraglide/messages";
  import { localizeHref } from "$lib/paraglide/runtime";
  import { intlLocale } from "$lib/core/formatting/dateTime";

  type Props = {
    overview: WidgetOverview;
    eneo: Eneo;
  };

  let { overview, eneo }: Props = $props();

  let review = $state.raw<WidgetOverviewItem | null>(null);
  let toPause = $state<WidgetOverviewItem | null>(null);
  const lockingPause = $derived(toPause?.status === "paused");
  let busyId = $state<string | null>(null);

  let opener: HTMLElement | null = null;
  let actionId: string;

  function openAction(button: HTMLElement, item: WidgetOverviewItem, action: "pause" | "activate") {
    // Safari can dispatch a click without moving focus to its button.
    opener = button;
    actionId = item.id;
    button.focus({ preventScroll: true });
    if (action === "pause") toPause = item;
    else review = item;
  }

  function updatedItem() {
    // A changed status replaces the button. With the active filter on, the
    // entire card can disappear when a widget is paused.
    return (
      document.getElementById(`widget-overview-title-${actionId}`) ??
      document.getElementById("widget-overview-only-active")
    );
  }

  async function pause(item: WidgetOverviewItem) {
    busyId = item.id;
    try {
      await eneo.widgets.pause({ id: item.id });
      try {
        await invalidateAll();
      } finally {
        toPause = null;
      }
    } catch (error) {
      toastWidgetError(error, m.widget_admin_could_not_pause());
    } finally {
      busyId = null;
    }
  }

  let onlyActive = $state(false);

  const locale = intlLocale();
  const number = new Intl.NumberFormat(locale);
  const day = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short" });

  const items = $derived(
    onlyActive ? overview.items.filter((item) => item.status === "active") : overview.items
  );

  function widgetHref(item: WidgetOverviewItem) {
    return localizeHref(
      `/spaces/${item.space_id}/assistants/${item.target_id}/widget?widget=${item.id}`
    );
  }

  function blockedReason(item: WidgetOverviewItem): string {
    const reasons = item.activation_blockers.map(blockerLabel);
    return reasons.join(", ");
  }

  function budgetPercent(item: WidgetOverviewItem) {
    if (!item.daily_token_budget) return 0;
    return Math.min(100, Math.round((item.budget_used_today / item.daily_token_budget) * 100));
  }
</script>

<div class="flex flex-col gap-4">
  {#if overview.items.length > 0}
    <div class="flex items-center justify-end gap-2 pr-3">
      <Label for="widget-overview-only-active">{m.widget_admin_overview_only_active()}</Label>
      <Switch id="widget-overview-only-active" bind:checked={onlyActive} />
    </div>
  {/if}

  {#if items.some((item) => item.status === "draft" || isWidgetPaused(item.status))}
    <p id="widget-overview-activation" class="text-secondary text-sm">
      {items.some((item) => item.access_review?.approval_required)
        ? m.widget_admin_external_tools_note()
        : m.widget_admin_visitor_access_specialists()}
    </p>
  {/if}

  {#if overview.items.length === 0}
    <p class="text-secondary text-sm">{m.widget_admin_overview_empty()}</p>
  {:else}
    <ul
      class="grid grid-cols-1 gap-4 xl:grid-cols-2"
      aria-label={m.widget_admin_overview_caption()}
    >
      {#each items as item (item.id)}
        {@const servers = item.status === "archived" ? [] : externalToolServers(item.access_review)}
        <li>
          <Card.Root class="h-full">
            <Card.Header class="flex flex-wrap justify-between gap-3 border-b wrap-anywhere">
              <div class="grid min-w-0 flex-1 basis-52 gap-1">
                <Card.Title>
                  <h2
                    id={`widget-overview-title-${item.id}`}
                    tabindex="-1"
                    class="flex flex-wrap items-center gap-2 focus-visible:outline-2 focus-visible:outline-offset-2"
                  >
                    {#if item.status === "archived"}
                      {item.name}
                    {:else}
                      <!-- eslint-disable svelte/no-navigation-without-resolve -- localized href built from typed route segments -->
                      <a class="underline-offset-2 hover:underline" href={widgetHref(item)}
                        >{item.name}</a
                      >
                      <!-- eslint-enable svelte/no-navigation-without-resolve -->
                    {/if}
                    <WidgetStatusBadge status={item.status} />
                  </h2>
                </Card.Title>
                <Card.Description>
                  {item.space_name ?? "–"} · {item.assistant_name ?? "–"} ·
                  {item.allowed_origins.length === 1
                    ? m.widget_admin_overview_origins_one()
                    : m.widget_admin_overview_origins({
                        count: number.format(item.allowed_origins.length)
                      })}
                </Card.Description>
              </div>
              {#if item.status !== "archived"}
                <Card.Action class="min-w-0">
                  <!-- eslint-disable svelte/no-navigation-without-resolve -- localized href built from typed route segments -->
                  <a
                    class="text-accent-stronger inline-flex items-center gap-1 text-sm underline underline-offset-2"
                    href={widgetHref(item)}
                    aria-label={m.widget_admin_overview_open({ name: item.name })}
                  >
                    {m.widget_admin_open()}
                    <ArrowRight class="size-4 shrink-0" aria-hidden="true" />
                  </a>
                  <!-- eslint-enable svelte/no-navigation-without-resolve -->
                </Card.Action>
              {/if}
            </Card.Header>
            <Card.Content class="flex flex-col gap-4">
              {#if item.status === "active" && blockedReason(item)}
                <!-- Live, but not serving as configured: say so where the badge says "Aktiv". -->
                <p class="bg-warning-dimmer text-warning-stronger rounded-lg px-3 py-2 text-sm">
                  {m.widget_admin_overview_active_issues({ reasons: blockedReason(item) })}
                </p>
              {/if}
              {#if item.status !== "archived"}
                {#if servers.length > 0}
                  <!-- The widget's reach beyond Eneo: what an anonymous visitor can make the assistant call. -->
                  <p class="text-secondary text-sm">
                    {m.widget_admin_overview_external_tools({
                      servers: servers.join(", ")
                    })}
                  </p>
                {/if}
                <details>
                  <summary class="pointer-coarse:min-h-11 cursor-pointer text-sm font-medium"
                    >{m.widget_admin_review_access()}</summary
                  >
                  <div class="mt-2">
                    <p class="text-secondary mb-2 text-sm">
                      {m.widget_admin_visitor_access_description()}
                    </p>
                    <WidgetAccessReview widget={item} />
                  </div>
                </details>
              {/if}
              <dl class="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-5">
                <div>
                  <dt class="text-secondary text-xs">{m.widget_admin_overview_questions_7d()}</dt>
                  <dd class="text-lg font-semibold tabular-nums">
                    {number.format(item.questions_7d)}
                  </dd>
                </div>
                <div>
                  <dt class="text-secondary text-xs">{m.widget_admin_overview_questions_30d()}</dt>
                  <dd class="text-lg font-semibold tabular-nums">
                    {number.format(item.questions_30d)}
                  </dd>
                </div>
                <div>
                  <dt class="text-secondary text-xs">{m.widget_admin_overview_tokens_30d()}</dt>
                  <dd class="text-lg font-semibold tabular-nums">
                    {number.format(item.input_tokens_30d + item.output_tokens_30d)}
                  </dd>
                </div>
                <div>
                  <dt class="text-secondary text-xs">{m.widget_admin_overview_blocked_30d()}</dt>
                  <dd
                    class={[
                      "text-lg font-semibold tabular-nums",
                      item.blocked_30d > 0 && "text-warning-stronger"
                    ]}
                  >
                    {number.format(item.blocked_30d)}
                  </dd>
                </div>
                <div>
                  <dt class="text-secondary text-xs">{m.widget_admin_overview_feedback_30d()}</dt>
                  <dd class="text-lg font-semibold tabular-nums">
                    {m.widget_admin_overview_feedback_value({
                      helpful: number.format(item.helpful_30d),
                      unhelpful: number.format(item.unhelpful_30d)
                    })}
                  </dd>
                </div>
              </dl>

              <div class="flex flex-col gap-1">
                <div class="flex items-baseline justify-between text-xs">
                  <span class="text-secondary">{m.widget_admin_overview_budget_today()}</span>
                  <span>
                    {#if item.status === "active"}
                      {m.widget_admin_budget_used({
                        used: number.format(item.budget_used_today),
                        budget: number.format(item.daily_token_budget)
                      })}
                    {:else}
                      {m.widget_admin_overview_budget_inactive({
                        budget: number.format(item.daily_token_budget)
                      })}
                    {/if}
                  </span>
                </div>
                <div
                  class="bg-secondary h-1.5 overflow-hidden rounded-full"
                  role="progressbar"
                  aria-label={m.widget_admin_overview_budget_today()}
                  aria-valuemin="0"
                  aria-valuemax="100"
                  aria-valuenow={budgetPercent(item)}
                  aria-valuetext={`${budgetPercent(item)} %`}
                >
                  <div
                    class={[
                      "h-full rounded-full",
                      !item.budget_allows_question || budgetPercent(item) >= 90
                        ? "bg-negative-default"
                        : "bg-accent-default"
                    ]}
                    style:width="{budgetPercent(item)}%"
                  ></div>
                </div>
                {#if item.status === "active" && !item.budget_allows_question}<p
                    class="text-warning-stronger text-sm"
                  >
                    {m.widget_admin_overview_budget_stopped()}
                  </p>{/if}
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2">
                <p class="text-secondary text-xs">
                  {m.widget_admin_overview_last_activity()}:
                  {item.last_activity
                    ? day.format(new Date(item.last_activity))
                    : m.widget_admin_overview_never()}
                </p>
                {#if item.status !== "archived"}
                  <div
                    role="group"
                    aria-label={m.widget_admin_overview_actions({ name: item.name })}
                    class="flex flex-wrap items-center gap-2"
                  >
                    {#if item.status === "paused"}
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === item.id}
                        onclick={(event) => openAction(event.currentTarget, item, "pause")}
                      >
                        <LockKeyhole aria-hidden="true" data-icon="inline-start" />
                        {m.widget_admin_lock_pause()}
                      </Button>
                    {/if}
                    {#if item.status === "active"}
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === item.id}
                        onclick={(event) => openAction(event.currentTarget, item, "pause")}
                      >
                        <Pause aria-hidden="true" data-icon="inline-start" />
                        {m.widget_admin_pause()}
                      </Button>
                    {:else}
                      {@const reason = blockedReason(item)}
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === item.id || reason !== ""}
                        aria-describedby={reason
                          ? `widget-overview-blocked-${item.id}`
                          : "widget-overview-activation"}
                        onclick={(event) => openAction(event.currentTarget, item, "activate")}
                      >
                        <Play aria-hidden="true" data-icon="inline-start" />
                        {isWidgetPaused(item.status)
                          ? m.widget_admin_resume()
                          : m.widget_admin_activate()}
                      </Button>
                      {#if reason}
                        <p
                          id={`widget-overview-blocked-${item.id}`}
                          class="text-warning-stronger w-full text-xs"
                        >
                          {m.widget_admin_overview_blocked({ reasons: reason })}
                        </p>
                      {/if}
                    {/if}
                  </div>
                {/if}
              </div>
            </Card.Content>
          </Card.Root>
        </li>
      {/each}
    </ul>
  {/if}
</div>

{#if review}
  {@const selected = review}
  <WidgetActivation
    widget={selected}
    close={() => {
      void restoreWidgetFocus(opener, updatedItem);
      review = null;
    }}
    latest={async () => {
      // The tenant administrator may not be a member of this space.
      const current = await eneo.widgets.overview();
      return current.items.find((item) => item.id === selected.id) ?? null;
    }}
    reload={invalidateAll}
    confirm={async () => {
      if (!selected.access_review) return;
      await eneo.widgets.activate({
        id: selected.id,
        revision: selected.revision,
        access_fingerprint: selected.access_review.fingerprint
      });
      await invalidateAll();
    }}
  />
{/if}

<WidgetPublicationDialog
  open={toPause !== null}
  title={lockingPause
    ? m.widget_admin_overview_lock_pause_title({ name: toPause?.name ?? "" })
    : m.widget_admin_overview_pause_title({ name: toPause?.name ?? "" })}
  description={lockingPause
    ? m.widget_admin_overview_lock_pause_description()
    : m.widget_admin_overview_pause_description()}
  confirmLabel={lockingPause ? m.widget_admin_lock_pause() : m.widget_admin_pause()}
  loading={busyId !== null}
  focusAfterClose={() => (opener?.isConnected ? opener : updatedItem())}
  close={() => (toPause = null)}
  confirm={() => {
    if (toPause) void pause(toPause);
  }}
  destructive
/>
