import assert from "node:assert/strict";
import { test } from "node:test";
import {
  canPublishWidget,
  isWidgetPaused,
  retentionChange,
  widgetRetentionDays
} from "./publication.js";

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

test("a shorter period needs confirmation once the widget has had visitors", () => {
  const widget = { privacy: { retention_days: 30 }, access_review: null };
  assert.equal(retentionChange({ ...widget, status: "draft" }, 0), "save");
  for (const status of ["active", "paused", "paused_by_admin", "archived"]) {
    const current = { ...widget, status };
    assert.equal(retentionChange(current, 0), "confirm");
    assert.equal(retentionChange(current, 29), "confirm");
    assert.equal(retentionChange(current, 30), "unchanged");
    assert.equal(retentionChange(current, 31), "save");
  }
});

test("only reductions below both the configured and effective period need confirmation", () => {
  const current = {
    status: "active",
    privacy: { retention_days: 30 },
    access_review: { retention_days: 14 }
  };
  assert.equal(retentionChange(current, 13), "confirm");
  assert.equal(retentionChange(current, 14), "save");
  assert.equal(retentionChange(current, 15), "save");
  assert.equal(retentionChange({ ...current, access_review: { retention_days: 0 } }, 0), "save");
  assert.equal(retentionChange({ ...current, access_review: { retention_days: 45 } }, 31), "save");
});

test("an omitted period has the API default, while zero means storage is off", () => {
  const current = { status: "active", privacy: {}, access_review: null };
  assert.equal(widgetRetentionDays(current), 30);
  assert.equal(retentionChange(current, 1), "confirm");
  const off = { ...current, privacy: { retention_days: 0 } };
  assert.equal(widgetRetentionDays(off), 0);
  assert.equal(retentionChange(off, 0), "unchanged");
  assert.equal(retentionChange(off, 1), "save");
});
