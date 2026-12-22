import assert from "node:assert/strict";
import test from "node:test";

import { initWidgets } from "./widgets.js";

test("publishing submits only the reviewed template fingerprint", async () => {
  const calls = [];
  const widgets = initWidgets({
    fetch: async (endpoint, request) => {
      calls.push({ endpoint, request });
      return { id: "template-id" };
    }
  });
  await widgets.templates.publish({
    id: "template-id",
    publication_fingerprint: "review",
    linked_widgets: 3
  });
  assert.deepEqual(calls, [
    {
      endpoint: "/api/v1/admin/widget-templates/{id}/publish/",
      request: {
        method: "post",
        requestBody: { "application/json": { publication_fingerprint: "review" } },
        params: { path: { id: "template-id" } }
      }
    }
  ]);
});

test("activation submits the reviewed revision with the widget id", async () => {
  const calls = [];
  const widgets = initWidgets({
    fetch: async (endpoint, request) => {
      calls.push({ endpoint, request });
      return { id: "widget-id" };
    }
  });

  await widgets.activate({ id: "widget-id", revision: 42, access_fingerprint: "review" });

  assert.deepEqual(calls, [
    {
      endpoint: "/api/v1/widgets/{id}/activate/",
      request: {
        method: "post",
        requestBody: { "application/json": { revision: 42, access_fingerprint: "review" } },
        params: { path: { id: "widget-id" } }
      }
    }
  ]);
});
