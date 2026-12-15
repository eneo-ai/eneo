import { describe, expect, it } from "vitest";
import { releases, visibleEntries, type Release } from "@eneo/whats-new";
import { hasPermission, type Permission } from "@/lib/auth/permissions";
import {
  areasPresent,
  filterEntries,
  isReadRelease,
  pendingAnnouncement,
  shouldShowAnnouncement,
  tourEntries
} from "./release-model";

const release: Release = {
  version: "2.2.0",
  date: "2026-09-01",
  entries: [
    {
      id: "chat",
      type: "new",
      area: "chat",
      title: { en: "Chat", sv: "Chatt" },
      body: { en: "Body", sv: "Text" }
    },
    {
      id: "admin",
      type: "new",
      area: "admin",
      audience: "admin",
      title: { en: "Admin", sv: "Admin" },
      body: { en: "Body", sv: "Text" },
      showMe: { href: "/admin", anchor: "admin" }
    }
  ]
};

describe("What's new release behavior", () => {
  it("offers the flow editor news to current and legacy managers only", () => {
    const editorNews = [
      "flow-chat-structured-results",
      "flow-chat-diagrams",
      "flow-chat-saved-changes",
      "flow-chat-step-models",
      "flow-chat-confirmed-mode",
      "flow-chat-phone-workspace",
      "flow-chat-tablet-answer",
      "flow-review-retry",
      "flow-duplicate-read-preview"
    ];
    const visible = (...permissions: Permission[]) => {
      const can = hasPermission({ roles: [{ permissions }] });
      return releases.flatMap((item) => visibleEntries(item, can).map((entry) => entry.id));
    };
    const reader = visible("flows_view", "flows_run", "flows_trace", "admin");
    expect(reader.filter((id) => editorNews.includes(id))).toEqual([]);
    expect(reader).toContain("chat-token-estimate-files");
    expect(visible("flows_manage")).toEqual(expect.arrayContaining(editorNews));
    expect(visible("flows")).toEqual(expect.arrayContaining(editorNews));
  });

  it("keeps announcement and read markers separate", () => {
    expect(pendingAnnouncement(true, release, null)).toBe(release);
    expect(pendingAnnouncement(true, release, "2.2.0")).toBeNull();
    expect(pendingAnnouncement(true, release, "2.3.0")).toBeNull();
    expect(pendingAnnouncement(true, release, undefined)).toBeNull();
    expect(pendingAnnouncement(false, release, null)).toBeNull();
    expect(isReadRelease(release, "2.1.0")).toBe(false);
    expect(isReadRelease(release, "2.2.0")).toBe(true);
  });

  it("holds a release back for a Later reminder until it is due, while unread", () => {
    expect(pendingAnnouncement(true, release, "2.2.0", "waiting", true)).toBeNull();
    expect(pendingAnnouncement(true, release, "2.2.0", "due", true)).toBe(release);
    // Reading the release cancels its reminder.
    expect(pendingAnnouncement(true, release, "2.2.0", "due", false)).toBeNull();
    expect(pendingAnnouncement(true, release, null, "waiting", true)).toBeNull();
    expect(pendingAnnouncement(true, release, "2.3.0", "due", true)).toBeNull();
    expect(pendingAnnouncement(true, release, "2.2.0", null, true)).toBeNull();
  });

  it("does not announce a dated release to a newer account", () => {
    expect(shouldShowAnnouncement(release, "2026-09-02T00:00:00Z")).toBe(false);
    expect(shouldShowAnnouncement(release, "2026-08-31T00:00:00Z")).toBe(true);
    expect(shouldShowAnnouncement({ ...release, date: undefined }, "2026-10-01T00:00:00Z")).toBe(
      true
    );
  });

  it("hides admin content from non-admins in lists, filters, and tours", () => {
    expect(areasPresent(release, () => false)).toEqual(["chat"]);
    expect(
      filterEntries(release, { area: null, showMeOnly: false }, () => false).map((e) => e.id)
    ).toEqual(["chat"]);
    expect(tourEntries(release, () => false)).toEqual([]);
    expect(tourEntries(release, () => true).map((e) => e.id)).toEqual(["admin"]);
  });
});
