import assert from "node:assert/strict";
import test from "node:test";

import { initWidgets } from "./widgets.js";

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
