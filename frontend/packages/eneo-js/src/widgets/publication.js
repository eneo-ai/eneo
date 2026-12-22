// @ts-check
/** @typedef {import("../types/schema").components["schemas"]["WidgetStatus"]} WidgetStatus */

/** @param {WidgetStatus} status */
export function isWidgetPaused(status) {
  return status === "paused" || status === "paused_by_admin";
}

/**
 * The editor is already scoped to users who can manage this widget.
 * Publication also governs changes to protected settings on a live widget.
 * @param {WidgetStatus} status
 * @param {{require_admin_approval: boolean} | null} policy
 * @param {boolean} isAdmin
 */
export function canPublishWidget(status, policy, isAdmin) {
  return (
    status !== "archived" &&
    (isAdmin || (status !== "paused_by_admin" && policy?.require_admin_approval === false))
  );
}

/** @typedef {Pick<import("../types/schema").components["schemas"]["WidgetPublic"], "status" | "privacy" | "access_review">} RetentionWidget */

/**
 * WidgetPrivacy defaults to 30 days. An explicit zero disables storage.
 * @param {RetentionWidget} widget
 */
export function widgetRetentionDays(widget) {
  return widget.privacy.retention_days ?? 30;
}

/**
 * A draft has had no visitors. For a live or previously live widget, ask
 * before cleanup could delete conversations. The server's review can
 * already limit retention to less than the configured period.
 * @param {RetentionWidget} widget
 * @param {number} days A validated period from the editor.
 * @returns {"unchanged" | "confirm" | "save"}
 */
export function retentionChange(widget, days) {
  const configured = widgetRetentionDays(widget);
  if (days === configured) return "unchanged";
  const kept = Math.min(configured, widget.access_review?.retention_days ?? configured);
  return widget.status !== "draft" && days < kept ? "confirm" : "save";
}
