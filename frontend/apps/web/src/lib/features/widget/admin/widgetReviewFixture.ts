/* eslint-disable eneo/no-raw-color -- fixtures use literal widget colours */
import type { Widget, WidgetOverviewItem } from "@eneo/eneo-js";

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
    changes_since_approval: [],
    allowed_origins: ["https://www.kommun.se"],
    show_sources: true,
    show_specialist_answers: false,
    show_tool_activity: false,
    store_feedback_text: false,
    retention_days: 30,
    daily_token_budget: 500000,
    messages_per_visitor_10min: 10,
    messages_per_ip_hour: 60,
    max_question_chars: 800,
    max_session_turns: 30,
    bot_protection: "altcha"
  };
}

export function reviewedWidget(overrides: Partial<Widget> = {}): Widget {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    public_id: "wgt_test",
    space_id: "s1",
    target_id: "a1",
    target_type: "assistant",
    created_at: "2026-09-01T00:00:00Z",
    name: "Kontaktchatt",
    status: "active",
    activated_at: overrides.status === "draft" ? null : "2026-09-01T00:00:00Z",
    revision: 0,
    token_generation: 1,
    language: "sv",
    texts: { title: "", welcome: "", suggested_questions: [], subtitle: "AI" },
    theme: { primary_color: "#1F4E79", radius: 12, color_scheme: "auto" },
    persona: { name: "", avatar_icon_id: null, avatar_in_launcher: false },
    limits: {
      daily_token_budget: 4000,
      max_question_chars: 2000,
      messages_per_visitor_10min: 10,
      messages_per_ip_hour: 60,
      max_session_turns: 30
    },
    privacy: { retention_days: 30, store_feedback_text: false },
    allowed_origins: ["https://www.kommun.se"],
    bot_protection: "altcha",
    show_sources: true,
    show_tool_activity: true,
    show_specialist_answers: false,
    activation_blockers: [],
    access_review: accessReview(),
    updated_at: "2026-09-21T10:00:00Z",
    ...overrides
  };
}
