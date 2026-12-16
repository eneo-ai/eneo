// @ts-check
/** @typedef {import("../types/schema").components["schemas"]["WidgetResource"]} Resource */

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
