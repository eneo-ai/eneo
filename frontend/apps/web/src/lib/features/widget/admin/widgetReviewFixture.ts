import type { WidgetOverviewItem } from "@eneo/eneo-js";

export function accessReview(
  resources: NonNullable<
    WidgetOverviewItem["access_review"]
  >["assistants"][number]["resources"] = [],
  approval = false
): NonNullable<WidgetOverviewItem["access_review"]> {
  return {
    fingerprint: "abc",
    assistants: [{ assistant_id: "a1", name: "Kontakt", resources }],
    approval_required: approval,
    allowed_origins: ["https://www.kommun.se"],
    show_sources: true,
    show_specialist_answers: false,
    show_tool_activity: false,
    store_feedback_text: false,
    retention_days: 30,
    daily_token_budget: 500000,
    bot_protection: "altcha"
  };
}
