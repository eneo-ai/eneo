/* eslint-disable eneo/no-raw-color -- fixtures use literal widget colours */
import type { Widget, WidgetTemplate } from "../autosave";
import type { WidgetPolicy } from "../queries";
import type { WidgetOverviewItem } from "./queries";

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
    id: "w1",
    public_id: "wgt_aaaaaaaaaaaaaaaaaaaaaa",
    space_id: "s1",
    target_type: "assistant",
    target_id: "a1",
    status: "draft",
    token_generation: 0,
    revision: 3,
    name: "Kaffe",
    texts: {
      title: "Kaffehjälpen",
      subtitle: "Du chattar med en AI-assistent.",
      welcome: "Hej!",
      placeholder: "",
      suggested_questions: [],
      footer_text: "",
      footer_link_url: null,
      footer_link_label: ""
    },
    theme: { primary_color: "#1F4E79", radius: 12, color_scheme: "auto", position: "bottom-right" },
    persona: { name: "", avatar_icon_id: null, avatar_in_launcher: false },
    limits: {
      daily_token_budget: 500000,
      messages_per_visitor_10min: 10,
      messages_per_ip_hour: 60,
      max_question_chars: 1000,
      max_session_turns: 20
    },
    privacy: { retention_days: 30, store_feedback_text: false },
    language: "auto",
    allowed_origins: ["https://www.kommun.se"],
    bot_protection: "altcha",
    show_sources: true,
    show_tool_activity: true,
    show_specialist_answers: false,
    activation_blockers: [],
    access_review: accessReview(),
    template: null,
    updated_at: "2026-10-28T08:00:00Z",
    created_at: "2026-10-28T08:00:00Z",
    ...overrides
  };
}

export const texts = {
  title: "Fråga oss",
  welcome: "Hej!",
  placeholder: "",
  suggested_questions: [],
  subtitle: "Du chattar med en AI-assistent.",
  footer_text: "",
  footer_link_url: null,
  footer_link_label: ""
};

export const release = {
  texts,
  theme: { primary_color: "#1F4E79", radius: 12 },
  persona: { name: "", avatar_icon_id: null, avatar_in_launcher: false },
  language: "sv" as const,
  locked_groups: ["appearance", "language"] as WidgetTemplate["locked_groups"]
};

export function template(overrides: Partial<WidgetTemplate> = {}): WidgetTemplate {
  return {
    id: "t1",
    name: "Kommunmallen",
    description: "",
    ...release,
    is_default: false,
    linked_widgets: 3,
    publication_fingerprint: "reviewed",
    published_at: "2026-09-21T10:00:00Z",
    published_by_user_id: null,
    published: release,
    has_unpublished_changes: false,
    created_at: "2026-09-21T10:00:00Z",
    updated_at: "2026-09-21T10:00:00Z",
    ...overrides
  } as WidgetTemplate;
}

export const policy: WidgetPolicy = {
  max_daily_token_budget: 1000,
  min_retention_days: 0,
  max_retention_days: 365,
  allow_bot_protection_none: false,
  allow_external_tools: true,
  allow_web_search: true,
  require_admin_approval: false,
  require_access_approval: false
};

export function overviewItem(overrides: Partial<WidgetOverviewItem> = {}): WidgetOverviewItem {
  return {
    id: "w1",
    revision: 1,
    public_id: "wgt_aaaaaaaaaaaaaaaaaaaaaa",
    name: "Kontaktchatt",
    status: "active",
    space_id: "s1",
    space_name: "Kundtjänst",
    target_id: "a1",
    assistant_name: "Kontakt",
    allowed_origins: ["https://www.kommun.se"],
    activation_blockers: [],
    access_review: accessReview(),

    updated_at: "2026-10-28T08:00:00Z",
    daily_token_budget: 1000,
    budget_used_today: 0,
    budget_allows_question: true,
    questions_7d: 0,
    questions_30d: 0,
    input_tokens_30d: 0,
    output_tokens_30d: 0,
    blocked_30d: 0,
    helpful_30d: 0,
    unhelpful_30d: 0,
    last_activity: null,
    ...overrides
  };
}

export function overview(
  items: WidgetOverviewItem[],
  active = items.filter((i) => i.status === "active").length
) {
  return {
    items,
    totals: {
      widgets: items.length,
      active,
      questions_7d: 0,
      questions_30d: 0,
      tokens_30d: 0,
      blocked_30d: 0,
      helpful_30d: 0,
      unhelpful_30d: 0
    }
  };
}
