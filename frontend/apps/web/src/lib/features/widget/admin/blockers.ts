import { m } from "$lib/paraglide/messages";

/** Human-readable explanation of an activation blocker code from the API. */
export function blockerLabel(code: string): string {
  switch (code) {
    case "allowed_origins_empty":
      return m.widget_admin_blocker_allowed_origins_empty();
    case "subtitle_empty":
      return m.widget_admin_blocker_subtitle_empty();
    case "subtitle_required_for_legal_texts_lock":
      return m.widget_admin_blocker_legal_texts_lock_subtitle();
    case "target_not_published":
      return m.widget_admin_blocker_target_not_published();
    case "package_not_checked":
      return m.widget_admin_blocker_package_not_checked();
    case "package_unavailable":
      return m.widget_admin_blocker_package_unavailable();
    case "no_available_specialists":
      return m.widget_admin_blocker_no_specialists();
    case "target_cannot_answer":
      return m.widget_admin_blocker_target_cannot_answer();
    case "organization_space_unsupported":
      return m.widget_admin_blocker_organization_space_unsupported();
    case "personal_space_unsupported":
      return m.widget_admin_blocker_personal_space_unsupported();
    case "archived":
      return m.widget_admin_blocker_archived();
    case "daily_token_budget_exceeds_policy":
      return m.widget_admin_blocker_budget_policy();
    case "retention_below_policy_minimum":
      return m.widget_admin_blocker_retention_min();
    case "retention_above_policy_maximum":
      return m.widget_admin_blocker_retention_max();
    case "bot_protection_none_not_allowed":
      return m.widget_admin_blocker_bot_protection();
    case "external_tools_not_allowed":
      return m.widget_admin_blocker_external_tools_not_allowed();
    case "allowed_origin_too_broad":
      return m.widget_admin_blocker_origin_too_broad();
    default:
      return code;
  }
}
