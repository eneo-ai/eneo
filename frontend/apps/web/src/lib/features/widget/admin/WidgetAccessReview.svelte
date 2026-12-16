<script lang="ts">
  import { reviewRows } from "@eneo/eneo-js/widgets/access-review";
  import type { Widget, WidgetOverviewItem } from "@eneo/eneo-js";
  import { m } from "$lib/paraglide/messages";
  import { intlLocale } from "$lib/core/formatting/dateTime";
  let { widget }: { widget: Widget | WidgetOverviewItem } = $props();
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
  const pending = $derived(
    review?.assistants.some((a) => a.resources.some((item) => item.state === "pending"))
  );
</script>

<div class="flex flex-col gap-2 text-sm wrap-anywhere">
  {#if review}
    <p>
      {m.widget_admin_review_settings({
        days: number.format(review.retention_days),
        budget: number.format(review.daily_token_budget),
        protection:
          review.bot_protection === "altcha" ? "ALTCHA" : m.widget_admin_bot_protection_none()
      })}
    </p>
    <p>
      {m.widget_admin_review_flags({
        revision: String(widget.revision),
        sources: review.show_sources ? m.yes() : m.no(),
        specialists: review.show_specialist_answers ? m.yes() : m.no(),
        tools: review.show_tool_activity ? m.yes() : m.no(),
        feedback: review.store_feedback_text ? m.yes() : m.no()
      })}
    </p>
    {#if review.allowed_origins.length}
      <p>{m.widget_admin_review_embed({ origins: review.allowed_origins.join(", ") })}</p>
    {/if}
    {#each review.assistants as assistant (assistant.assistant_id)}
      <div>
        <p class="font-medium">{assistant.name}</p>
        {#if assistant.resources.length}
          <ul class="list-disc space-y-1 pl-5">
            {#each reviewRows(assistant.resources) as resource (resource.key)}
              <li>
                {[
                  kind[resource.kind],
                  resource.server,
                  resource.count ? number.format(resource.count) : resource.name,
                  state[resource.state]
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </li>
            {/each}
          </ul>
        {:else}
          <p class="text-secondary">{m.widget_admin_review_none()}</p>
        {/if}
      </div>
    {/each}
    <p class="text-secondary">
      {review.approval_required
        ? pending
          ? widget.status === "active"
            ? m.widget_admin_review_active_pending()
            : m.widget_admin_review_pending()
          : m.widget_admin_review_approved()
        : m.widget_admin_review_live()}
    </p>
    {#if !review.show_tool_activity && review.assistants.some( (a) => a.resources.some((r) => (r.kind === "tool" || r.kind === "web_search") && r.state === "allowed") )}
      <p class="text-secondary">{m.widget_admin_visitor_access_hidden()}</p>
    {/if}
  {:else}
    <p>{m.widget_admin_review_unavailable()}</p>
  {/if}
</div>
