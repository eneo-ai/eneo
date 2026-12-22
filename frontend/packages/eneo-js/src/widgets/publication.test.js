import assert from "node:assert/strict";
import { test } from "node:test";
import { canPublishWidget, isWidgetPaused } from "./publication.js";

test("widget editors need an explicit policy before publishing or changing live rules", () => {
  for (const status of ["draft", "active", "paused"]) {
    assert.equal(canPublishWidget(status, { require_admin_approval: false }, false), true);
    assert.equal(canPublishWidget(status, { require_admin_approval: true }, false), false);
    assert.equal(canPublishWidget(status, null, false), false);
    assert.equal(canPublishWidget(status, null, true), true);
  }
  assert.equal(canPublishWidget("archived", null, true), false);
});

test("only administrators can resume an administrative pause regardless of policy", () => {
  for (const require_admin_approval of [false, true]) {
    const policy = { require_admin_approval };
    assert.equal(canPublishWidget("paused_by_admin", policy, false), false);
    assert.equal(canPublishWidget("paused_by_admin", policy, true), true);
  }
  assert.equal(isWidgetPaused("paused_by_admin"), true);
  assert.equal(isWidgetPaused("paused"), true);
  assert.equal(isWidgetPaused("draft"), false);
  assert.equal(isWidgetPaused("active"), false);
});
