// @ts-check
/** @typedef {import("../types/schema").components["schemas"]["WidgetResource"]} Resource */

/**
 * A server appears once even when several assistants use its tools.
 * Web search has its own policy and is not an external tool selection.
 * @param {import("../types/schema").components["schemas"]["WidgetAccessReview"] | null} review
 */
export function externalToolServers(review) {
  /** @type {Map<string, string>} */
  const servers = new Map();
  if (!review) return [];
  for (const assistant of review.assistants) {
    for (const resource of assistant.resources) {
      if (
        resource.kind === "tool" &&
        resource.state === "allowed" &&
        resource.grant?.server_id &&
        resource.server_name
      ) {
        servers.set(resource.grant.server_id, resource.server_name);
      }
    }
  }
  return [...servers.values()];
}

/**
 * Group anonymous attachments by decision within one assistant. The server
 * keeps individual identities for approval, including same-name replacements.
 * @param {Resource[]} resources
 */
export function reviewRows(resources) {
  /** @type {Map<Resource["state"], number>} */
  const attachments = new Map();
  /** @type {{key: string, kind: Resource["kind"], state: Resource["state"], server?: string | null, name?: string, count?: number}[]} */
  const rows = [];
  for (const resource of resources) {
    if (resource.kind === "attachment") {
      attachments.set(resource.state, (attachments.get(resource.state) ?? 0) + 1);
    } else {
      rows.push({
        key: resource.grant ? JSON.stringify(resource.grant) : resource.kind,
        kind: resource.kind,
        name: resource.name,
        server: resource.server_name,
        state: resource.state
      });
    }
  }
  for (const [state, count] of attachments) {
    rows.push({ key: `attachment-${state}`, kind: "attachment", state, count });
  }
  return rows;
}

/**
 * Make the server's decisions scannable across all assistants. The number
 * next to a decision counts resources, including individual anonymous files.
 * @param {import("../types/schema").components["schemas"]["WidgetAccessReview"]} review
 * @param {boolean} active
 */
export function accessSummary(review, active) {
  /** @type {Resource["state"][]} */
  const decisions = ["pending", "allowed", "blocked", "unavailable"];
  const singleAssistant =
    review.assistants.length === 1 ? (review.assistants[0]?.name ?? null) : null;
  const rows = review.assistants.flatMap((assistant) =>
    reviewRows(assistant.resources).map((row) => ({
      ...row,
      key: assistant.assistant_id + ":" + row.key,
      assistant: singleAssistant || row.kind === "specialist" ? null : assistant.name
    }))
  );
  const groups = decisions.flatMap((state) => {
    const items = rows.filter((row) => row.state === state);
    if (!items.length) return [];
    return [{ state, items, count: items.reduce((sum, item) => sum + (item.count ?? 1), 0) }];
  });
  const pending = groups.some((group) => group.state === "pending");
  /** @type {"live" | "approved" | "activePending" | "pending"} */
  const policy = !review.approval_required
    ? "live"
    : !pending
      ? "approved"
      : active
        ? "activePending"
        : "pending";
  const tools = rows.filter((row) => row.kind === "tool" || row.kind === "web_search");
  return {
    groups,
    singleAssistant,
    policy,
    hasTools: tools.some((tool) => tool.state === "allowed" || tool.state === "pending"),
    hiddenTools: !review.show_tool_activity && tools.some((tool) => tool.state === "allowed")
  };
}
