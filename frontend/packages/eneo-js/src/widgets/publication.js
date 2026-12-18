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
