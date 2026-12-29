import { accessSummary } from "@eneo/eneo-js/widgets/access-review";
import { useLocale, useTranslations } from "use-intl";
import type { Widget } from "./queries";
import type { WidgetOverviewItem } from "./org/queries";

export function WidgetAccessReview({
  widget,
  heading: Heading = "h3",
  previousBudget
}: {
  widget: Widget | WidgetOverviewItem;
  heading?: "h3" | "h4";
  previousBudget?: number;
}) {
  const t = useTranslations();
  const number = new Intl.NumberFormat(useLocale());
  const review = widget.access_review;
  if (widget.status === "archived") return <p>{t("widget_admin_blocker_archived")}</p>;
  if (!review) return <p>{t("widget_admin_review_unavailable")}</p>;
  const kind = {
    specialist: t("widget_admin_kind_specialist"),
    collection: t("widget_admin_kind_collection"),
    website: t("widget_admin_kind_website"),
    integration: t("widget_admin_kind_integration"),
    attachment: t("widget_admin_kind_attachment"),
    tool: t("widget_admin_kind_tool"),
    web_search: t("widget_admin_kind_web_search")
  };
  const state = {
    allowed: t("widget_admin_access_allowed"),
    blocked: t("widget_admin_access_blocked"),
    pending: t("widget_admin_access_pending"),
    unavailable: t("widget_admin_access_unavailable")
  };
  const summary = accessSummary(review, widget.status === "active");
  const policy = {
    pending: t("widget_admin_review_pending"),
    activePending: t("widget_admin_review_active_pending"),
    approved: t("widget_admin_review_approved"),
    live: t("widget_admin_review_live")
  };
  const yesNo = (enabled: boolean) => (enabled ? t("yes") : t("no"));
  const sections = [
    {
      title: t("widget_admin_review_visibility"),
      rows: [
        [t("widget_admin_show_sources"), yesNo(review.show_sources)],
        [t("widget_admin_show_specialist_answers"), yesNo(review.show_specialist_answers)],
        [t("widget_admin_show_tool_activity"), yesNo(review.show_tool_activity)]
      ]
    },
    {
      title: t("widget_admin_review_settings"),
      rows: [
        [t("widget_admin_retention"), number.format(review.retention_days)],
        [t("widget_admin_daily_budget"), number.format(review.daily_token_budget)],
        [
          t("widget_admin_bot_protection"),
          review.bot_protection === "altcha" ? "ALTCHA" : t("widget_admin_bot_protection_none")
        ],
        [t("widget_admin_store_feedback_text"), yesNo(review.store_feedback_text)]
      ]
    },
    {
      title: t("widget_admin_limits"),
      rows: [
        [t("widget_admin_messages_per_visitor"), number.format(review.messages_per_visitor_10min)],
        [t("widget_admin_messages_per_ip"), number.format(review.messages_per_ip_hour)],
        [t("widget_admin_review_question_length"), number.format(review.max_question_chars)],
        [t("widget_admin_max_turns"), number.format(review.max_session_turns)]
      ]
    }
  ];
  return (
    <div className="flex min-w-0 flex-col gap-4 text-sm wrap-anywhere">
      <div className="bg-ax-sunken flex flex-wrap items-start justify-between gap-2 rounded-lg px-3 py-2">
        <dl className="flex min-w-0 flex-wrap gap-x-3">
          <dt className="font-medium">{t("widget_admin_review_embed")}</dt>
          <dd className="min-w-0">
            {review.allowed_origins.length
              ? review.allowed_origins.map((origin) => <div key={origin}>{origin}</div>)
              : t("widget_admin_review_no_origins")}
          </dd>
        </dl>
        <span className="text-ax-text-secondary">
          {t("widget_admin_review_revision", { revision: String(widget.revision) })}
        </span>
      </div>
      {previousBudget !== undefined && previousBudget !== review.daily_token_budget && (
        <p>
          {t("widget_admin_review_budget_change", {
            before: number.format(previousBudget),
            after: number.format(review.daily_token_budget)
          })}
        </p>
      )}
      {review.changes_since_approval.length > 0 && (
        <div>
          <Heading className="font-semibold">{t("widget_admin_review_grant_changes")}</Heading>
          <ul className="mt-1 list-disc pl-5">
            {review.changes_since_approval.map((change) => (
              <li key={change.kind}>
                {t("widget_admin_review_grant_change", {
                  kind: kind[change.kind],
                  added: number.format(change.added),
                  removed: number.format(change.removed)
                })}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-col gap-3">
        <div>
          <Heading className="text-base font-semibold">
            {summary.singleAssistant
              ? t("widget_admin_review_assistant", { name: summary.singleAssistant })
              : t("widget_admin_review_approval")}
          </Heading>
          <p className="text-ax-text-secondary">{policy[summary.policy]}</p>
        </div>
        {summary.groups.length === 0 && <p>{t("widget_admin_review_none")}</p>}
        {summary.groups.map((group) => (
          <div key={group.state}>
            <p
              className={
                group.state === "pending"
                  ? "bg-ax-orange-muted text-ax-orange rounded-md px-2 py-1 font-semibold"
                  : "font-medium"
              }
            >
              {state[group.state]} ({number.format(group.count)})
            </p>
            <ul aria-label={state[group.state]} className="mt-1 list-disc space-y-1 pl-5">
              {group.items.map((item) => (
                <li key={item.key}>
                  <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                    <span>
                      {item.count
                        ? `${kind[item.kind]} (${number.format(item.count)})`
                        : item.name || kind[item.kind]}
                    </span>
                    <span className="text-ax-text-secondary">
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
              ))}
            </ul>
          </div>
        ))}
        {summary.hasTools && (
          <p className="text-ax-text-secondary">{t("widget_admin_review_tools")}</p>
        )}
      </div>
      <div className="border-ax-border grid grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))] gap-3 border-t pt-3">
        {sections.map((section) => (
          <div key={section.title} className="bg-ax-sunken rounded-lg px-3 py-2 last:col-span-full">
            <Heading className="mb-1 font-semibold">{section.title}</Heading>
            <dl>
              {section.rows.map(([label, value]) => (
                <div key={label} className="flex flex-wrap justify-between gap-x-3 py-1">
                  <dt className="text-ax-text-secondary">{label}</dt>
                  <dd className="font-medium tabular-nums">{value}</dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
      </div>
      {summary.hiddenTools && (
        <p className="text-ax-text-secondary">{t("widget_admin_visitor_access_hidden")}</p>
      )}
    </div>
  );
}
