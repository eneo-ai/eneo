import test from "node:test";
import assert from "node:assert/strict";
import { accessSummary, externalToolServers, reviewRows } from "./access-review.js";

test("reviews count attachments separately by state and never render their titles", () => {
  const file = { kind: "attachment", name: "private.pdf", state: "allowed" };
  const rows = reviewRows([file, { ...file, state: "pending" }, file]);
  assert.deepEqual(
    rows.map(({ kind, state, count }) => [kind, state, count]),
    [
      ["attachment", "allowed", 2],
      ["attachment", "pending", 1]
    ]
  );
  assert.equal(JSON.stringify(rows).includes(file.name), false);
});

test("puts approvals first and keeps resources with the right assistant", () => {
  const attachment = { kind: "attachment", name: "private.pdf", state: "pending" };
  const review = {
    approval_required: true,
    show_tool_activity: false,
    assistants: [
      {
        assistant_id: "a",
        name: "Kontakt",
        resources: [
          { kind: "tool", name: "Sök", server_name: "Kommun", state: "allowed" },
          attachment,
          attachment
        ]
      },
      {
        assistant_id: "b",
        name: "Skola",
        resources: [
          { kind: "web_search", name: "", state: "unavailable" },
          { kind: "tool", name: "Sök", server_name: "Skola", state: "blocked" },
          attachment
        ]
      }
    ]
  };
  const summary = accessSummary(review, false);
  assert.deepEqual(
    summary.groups.map(({ state, count }) => [state, count]),
    [
      ["pending", 3],
      ["allowed", 1],
      ["blocked", 1],
      ["unavailable", 1]
    ]
  );
  assert.deepEqual(
    summary.groups[0].items.map((row) => [row.assistant, row.count]),
    [
      ["Kontakt", 2],
      ["Skola", 1]
    ]
  );
  assert.equal(JSON.stringify(summary).includes(attachment.name), false);
  assert.equal(summary.policy, "pending");
  assert.equal(summary.hiddenTools, true);
  assert.equal(accessSummary(review, true).policy, "activePending");
});

test("names a single assistant once, even with no resources", () => {
  const assistant = { assistant_id: "only", name: "Bibliotek", resources: [] };
  const review = { assistants: [assistant], approval_required: true };
  assert.equal(accessSummary(review, false).singleAssistant, "Bibliotek");
  assistant.resources.push({ kind: "website", name: "Katalog", state: "allowed" });
  const result = accessSummary(review, false);
  assert.equal(result.groups[0].items[0].assistant, null);
  assert.equal(result.groups[0].items[0].name, "Katalog");
});

test("distinguishes live changes from approval without any pending resources", () => {
  const review = { assistants: [], approval_required: true };
  assert.equal(accessSummary(review, false).policy, "approved");
  assert.equal(accessSummary({ ...review, approval_required: false }, true).policy, "live");
});

test("only reachable external servers appear once across all assistants", () => {
  const tool = { kind: "tool", server_name: "Cases", state: "allowed", grant: { server_id: "s1" } };
  const review = {
    assistants: [
      { resources: [tool, { ...tool, kind: "web_search", server_name: "Search" }] },
      {
        resources: [
          tool,
          { ...tool, state: "pending", server_name: "Pending", grant: { server_id: "s2" } },
          { ...tool, state: "blocked", server_name: "Blocked", grant: { server_id: "s3" } }
        ]
      }
    ]
  };
  assert.deepEqual(externalToolServers(review), ["Cases"]);
  assert.deepEqual(externalToolServers(null), []);
});
