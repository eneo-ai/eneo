<script lang="ts">
  import { accessSummary } from "@eneo/eneo-js/widgets/access-review";
  import type { Widget, WidgetOverviewItem } from "@eneo/eneo-js";
  import { m } from "$lib/paraglide/messages";
  import { intlLocale } from "$lib/core/formatting/dateTime";
  let {
    widget,
    heading = "h3",
    previousBudget
  }: {
    widget: Widget | WidgetOverviewItem;
    heading?: "h3" | "h4";
    previousBudget?: number;
  } = $props();
  const review = $derived(widget.access_review);
  const number = new Intl.NumberFormat(intlLocale());
  const kind = {
    specialist: m.widget_admin_kind_specialist(),
    collection: m.widget_admin_kind_collection(),
    website: m.widget_admin_kind_website(),
    integration: m.widget_admin_kind_integration(),
    attachment: m.widget_admin_kind_attachment(),
    tool: m.widget_admin_kind_tool(),
    web_search: m.widget_admin_kind_web_search()
  };
  const state = {
    allowed: m.widget_admin_access_allowed(),
    blocked: m.widget_admin_access_blocked(),
    pending: m.widget_admin_access_pending(),
    unavailable: m.widget_admin_access_unavailable()
  };
  const policy = {
    pending: m.widget_admin_review_pending(),
    activePending: m.widget_admin_review_active_pending(),
    approved: m.widget_admin_review_approved(),
    live: m.widget_admin_review_live()
  };
  const yesNo = (enabled: boolean) => (enabled ? m.yes() : m.no());
</script>

{#if widget.status === "archived"}
  <p>{m.widget_admin_blocker_archived()}</p>
{:else if review}
  {@const summary = accessSummary(review, widget.status === "active")}
  {@const sections = [
    {
      title: m.widget_admin_review_visibility(),
      rows: [
        [m.widget_admin_show_sources(), yesNo(review.show_sources)],
        [m.widget_admin_show_specialist_answers(), yesNo(review.show_specialist_answers)],
        [m.widget_admin_show_tool_activity(), yesNo(review.show_tool_activity)]
      ]
    },
    {
      title: m.widget_admin_review_settings(),
      rows: [
        [m.widget_admin_retention(), number.format(review.retention_days)],
        [m.widget_admin_daily_budget(), number.format(review.daily_token_budget)],
        [
          m.widget_admin_bot_protection(),
          review.bot_protection === "altcha" ? "ALTCHA" : m.widget_admin_bot_protection_none()
        ],
        [m.widget_admin_store_feedback_text(), yesNo(review.store_feedback_text)]
      ]
    },
    {
      title: m.widget_admin_limits(),
      rows: [
        [m.widget_admin_messages_per_visitor(), number.format(review.messages_per_visitor_10min)],
        [m.widget_admin_messages_per_ip(), number.format(review.messages_per_ip_hour)],
        [m.widget_admin_review_question_length(), number.format(review.max_question_chars)],
        [m.widget_admin_max_turns(), number.format(review.max_session_turns)]
      ]
    }
  ]}
  <div class="flex min-w-0 flex-col gap-4 text-sm wrap-anywhere">
    <div class="bg-secondary flex flex-wrap items-start justify-between gap-2 rounded-lg px-3 py-2">
      <dl class="flex min-w-0 flex-wrap gap-x-3">
        <dt class="font-medium">{m.widget_admin_review_embed()}</dt>
        <dd class="min-w-0">
          {#each review.allowed_origins as origin (origin)}
            <div>{origin}</div>
          {:else}
            {m.widget_admin_review_no_origins()}
          {/each}
        </dd>
      </dl>
      <span class="text-secondary"
        >{m.widget_admin_review_revision({ revision: String(widget.revision) })}</span
      >
    </div>
    {#if previousBudget !== undefined && previousBudget !== review.daily_token_budget}
      <p>
        {m.widget_admin_review_budget_change({
          before: number.format(previousBudget),
          after: number.format(review.daily_token_budget)
        })}
      </p>
    {/if}
    {#if review.changes_since_approval.length}
      <div>
        <svelte:element this={heading} class="font-semibold"
          >{m.widget_admin_review_grant_changes()}</svelte:element
        >
        <ul class="mt-1 list-disc pl-5">
          {#each review.changes_since_approval as change (change.kind)}
            <li>
              {m.widget_admin_review_grant_change({
                kind: kind[change.kind],
                added: number.format(change.added),
                removed: number.format(change.removed)
              })}
            </li>
          {/each}
        </ul>
      </div>
    {/if}
    <div class="flex flex-col gap-3">
      <div>
        <svelte:element this={heading} class="text-base font-semibold"
          >{summary.singleAssistant
            ? m.widget_admin_review_assistant({ name: summary.singleAssistant })
            : m.widget_admin_review_approval()}</svelte:element
        >
        <p class="text-secondary">{policy[summary.policy]}</p>
      </div>
      {#each summary.groups as group (group.state)}
        <div>
          <p
            class={group.state === "pending"
              ? "bg-warning-dimmer text-warning-stronger rounded-md px-2 py-1 font-semibold"
              : "font-medium"}
          >
            {state[group.state]} ({number.format(group.count)})
          </p>
          <ul aria-label={state[group.state]} class="mt-1 list-disc space-y-1 pl-5">
            {#each group.items as item (item.key)}
              <li>
                <div class="flex flex-wrap items-baseline justify-between gap-x-3">
                  <span
                    >{item.count
                      ? `${kind[item.kind]} (${number.format(item.count)})`
                      : item.name || kind[item.kind]}</span
                  >
                  <span class="text-secondary">
                    {[
                      item.name && item.name !== kind[item.kind] && kind[item.kind],
                      item.server,
                      item.assistant
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </span>
                </div>
              </li>
            {/each}
          </ul>
        </div>
      {:else}
        <p>{m.widget_admin_review_none()}</p>
      {/each}
      {#if summary.hasTools}<p class="text-secondary">{m.widget_admin_review_tools()}</p>{/if}
    </div>
    <div
      class="border-default grid grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))] gap-3 border-t pt-3"
    >
      {#each sections as section (section.title)}
        <div class="bg-secondary rounded-lg px-3 py-2 last:col-span-full">
          <svelte:element this={heading} class="mb-1 font-semibold">{section.title}</svelte:element>
          <dl>
            {#each section.rows as [label, value] (label)}
              <div class="flex flex-wrap justify-between gap-x-3 py-1">
                <dt class="text-secondary">{label}</dt>
                <dd class="font-medium tabular-nums">{value}</dd>
              </div>
            {/each}
          </dl>
        </div>
      {/each}
    </div>
    {#if summary.hiddenTools}<p class="text-secondary">
        {m.widget_admin_visitor_access_hidden()}
      </p>{/if}
  </div>
{:else}
  <p>{m.widget_admin_review_unavailable()}</p>
{/if}
