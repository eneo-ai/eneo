import { reviewRows } from "@eneo/eneo-js/widgets/access-review";
import { useLocale, useTranslations } from "use-intl";
import type { Widget } from "./queries";
import type { WidgetOverviewItem } from "./org/queries";

export function WidgetAccessReview({ widget }: { widget: Widget | WidgetOverviewItem }) {
  const t = useTranslations();
  const number = new Intl.NumberFormat(useLocale());
  const review = widget.access_review;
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
  const pending = review.assistants.some((a) =>
    a.resources.some((item) => item.state === "pending")
  );
  const notice = review.approval_required
    ? pending
      ? widget.status === "active"
        ? t("widget_admin_review_active_pending")
        : t("widget_admin_review_pending")
      : t("widget_admin_review_approved")
    : t("widget_admin_review_live");
  return (
    <div className="flex flex-col gap-2 text-sm wrap-anywhere">
      <p>
        {t("widget_admin_review_settings", {
          days: number.format(review.retention_days),
          budget: number.format(review.daily_token_budget),
          protection:
            review.bot_protection === "altcha" ? "ALTCHA" : t("widget_admin_bot_protection_none")
        })}
      </p>
      <p>
        {t("widget_admin_review_flags", {
          revision: String(widget.revision),
          sources: review.show_sources ? t("yes") : t("no"),
          specialists: review.show_specialist_answers ? t("yes") : t("no"),
          tools: review.show_tool_activity ? t("yes") : t("no"),
          feedback: review.store_feedback_text ? t("yes") : t("no")
        })}
      </p>
      {review.allowed_origins.length > 0 && (
        <p>{t("widget_admin_review_embed", { origins: review.allowed_origins.join(", ") })}</p>
      )}
      {review.assistants.map((assistant) => (
        <div key={assistant.assistant_id}>
          <p className="font-medium">{assistant.name}</p>
          {assistant.resources.length ? (
            <ul className="list-disc space-y-1 pl-5">
              {reviewRows(assistant.resources).map((resource) => (
                <li key={resource.key}>
                  {[
                    kind[resource.kind],
                    resource.server,
                    resource.count ? number.format(resource.count) : resource.name,
                    state[resource.state]
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-ax-text-secondary">{t("widget_admin_review_none")}</p>
          )}
        </div>
      ))}
      <p className="text-ax-text-secondary">{notice}</p>
      {!review.show_tool_activity &&
        review.assistants.some((a) =>
          a.resources.some(
            (r) => (r.kind === "tool" || r.kind === "web_search") && r.state === "allowed"
          )
        ) && <p className="text-ax-text-secondary">{t("widget_admin_visitor_access_hidden")}</p>}
    </div>
  );
}
