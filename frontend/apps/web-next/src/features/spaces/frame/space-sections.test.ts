import { describe, expect, it } from "vitest";
import { spaceHasPermission, type ResourcePermission, type SpaceResource } from "../space";
import { makeCollection, makeSpace, makeWebsite } from "../testing/space-fixture";
import {
  ownKnowledgeCount,
  phoneSections,
  spaceLandingHref,
  spaceNavGroups,
  spaceRoute,
  spaceSections
} from "./space-sections";

const canFor =
  (space: ReturnType<typeof makeSpace>) => (action: ResourcePermission, resource: SpaceResource) =>
    spaceHasPermission(space, action, resource);

describe("spaceSections", () => {
  it("lists every tab of a shared space with the counts the space carries", () => {
    const space = makeSpace({
      assistants: [{ id: "a1" }, { id: "a2" }],
      groupChats: [{ id: "g1" }],
      apps: [{ id: "p1" }],
      collections: [makeCollection(), makeCollection({ id: "shared", space_id: "other" })],
      websites: [makeWebsite()],
      members: [{ id: "u1" }, { id: "u2" }]
    });
    const sections = spaceSections(space, canFor(space), "space-1");

    expect(sections.map((section) => section.id)).toEqual([
      "overview",
      "assistants",
      "apps",
      "knowledge",
      "skills",
      "members",
      "settings"
    ]);
    expect(Object.fromEntries(sections.map((section) => [section.id, section.count]))).toEqual({
      overview: undefined,
      assistants: 3,
      apps: 1,
      // The collection shared in from another space is not this space's knowledge.
      knowledge: 2,
      skills: undefined,
      members: 2,
      settings: undefined
    });
    expect(sections[3]?.href).toBe("/spaces/space-1/knowledge");
  });

  it("keeps the personal space without members and settings, as its permissions say", () => {
    const space = makeSpace({
      permissions: ["read"],
      overrides: {
        personal: true,
        members: { items: [], count: 0, permissions: [] }
      }
    });
    const ids = spaceSections(space, canFor(space), "personal").map((section) => section.id);
    expect(ids).toEqual(["overview", "assistants", "apps", "knowledge", "skills"]);
  });

  it("limits the organization space to knowledge, skills and settings", () => {
    const space = makeSpace({ overrides: { organization: true } });
    const ids = spaceSections(space, canFor(space), "organization").map((section) => section.id);
    expect(ids).toEqual(["knowledge", "skills", "settings"]);
    expect(
      spaceLandingHref(spaceSections(space, canFor(space), "organization"), "organization")
    ).toBe("/spaces/organization/knowledge");
  });

  it("hides tabs the user may not read", () => {
    const space = makeSpace({
      resourcePermissions: [],
      skillPermissions: [],
      permissions: ["read"]
    });
    expect(spaceSections(space, canFor(space), "space-1").map((section) => section.id)).toEqual([
      "overview"
    ]);
  });

  it("counts the flows on their tab once their list is read", () => {
    const space = makeSpace({});
    const flowsTab = (flowCount?: number) =>
      spaceSections(space, canFor(space), "space-1", { flows: true, flowCount }).find(
        (section) => section.id === "flows"
      );
    expect(flowsTab()).not.toHaveProperty("count");
    expect(flowsTab(4)?.count).toBe(4);
  });
  it("adds flows after the apps only when the tenant has them", () => {
    const space = makeSpace({});
    const ids = (flows: boolean) =>
      spaceSections(space, canFor(space), "space-1", { flows }).map((section) => section.id);
    expect(ids(false)).not.toContain("flows");
    expect(ids(true).slice(2, 4)).toEqual(["apps", "flows"]);
    expect(spaceSections(space, canFor(space), "space-1", { flows: true })[3]?.href).toBe(
      "/spaces/space-1/flows"
    );

    const org = makeSpace({ overrides: { organization: true } });
    expect(
      spaceSections(org, canFor(org), "organization", { flows: true }).map((section) => section.id)
    ).not.toContain("flows");
  });

  it("shows flows by the tenant's flows gate alone, apart from the apps", () => {
    const noApps = makeSpace({});
    noApps.applications!.apps.permissions = [];
    const ids = (space: ReturnType<typeof makeSpace>, flows: boolean) =>
      spaceSections(space, canFor(space), "space-1", { flows }).map((section) => section.id);
    expect(ids(noApps, true)).toContain("flows");
    expect(ids(noApps, true)).not.toContain("apps");
    expect(ids(makeSpace({}), false)).toContain("apps");
    expect(ids(makeSpace({}), false)).not.toContain("flows");
  });

  it("counts only the space's own knowledge", () => {
    const space = makeSpace({
      collections: [makeCollection(), makeCollection({ id: "x", space_id: "org" })],
      integrations: [{ id: "i1", space_id: "space-1" }]
    });
    expect(ownKnowledgeCount(space)).toBe(2);
  });
});

describe("spaceRoute", () => {
  it("renders the chat full-bleed", () => {
    expect(spaceRoute(["chat"])).toEqual({ kind: "chat" });
  });

  it("marks a tab's own page and the pages below it", () => {
    expect(spaceRoute(["knowledge"])).toEqual({
      kind: "page",
      section: "knowledge",
      isSectionRoot: true
    });
    expect(spaceRoute(["knowledge", "collections", "c1"])).toEqual({
      kind: "page",
      section: "knowledge",
      isSectionRoot: false
    });
    expect(spaceRoute(["apps", "p1"])).toEqual({
      kind: "page",
      section: "apps",
      isSectionRoot: false
    });
    expect(spaceRoute(["group-chats", "g1"])).toMatchObject({
      section: "assistants",
      isSectionRoot: false
    });
    expect(spaceRoute([])).toEqual({ kind: "page", section: null, isSectionRoot: false });
  });

  it("lets the assistant, app and group-chat editors own the surface", () => {
    expect(spaceRoute(["assistants", "a1", "edit"])).toEqual({ kind: "editor" });
    expect(spaceRoute(["apps", "p1", "edit"])).toEqual({ kind: "editor" });
    expect(spaceRoute(["group-chats", "g1", "edit"])).toEqual({ kind: "editor" });
    expect(spaceRoute(["assistants", "a1", "widget"])).toEqual({ kind: "editor" });
    expect(spaceRoute(["apps", "p1", "widget"])).not.toEqual({ kind: "editor" });
    // Only the editor itself: an app's run page and results keep the frame.
    expect(spaceRoute(["apps", "p1", "results", "r1"])).toMatchObject({ kind: "page" });
    expect(spaceRoute(["skills", "s1"], true)).toEqual({ kind: "editor" });
    expect(spaceRoute(["skills", "new"], true)).toMatchObject({ kind: "page" });
    expect(spaceRoute(["skills", "s1"])).toMatchObject({ kind: "page" });
    expect(spaceRoute(["skills", "s1", "edit"])).toMatchObject({ kind: "page", section: "skills" });
  });

  it("gives a flow's page the workspace and keeps the flow list a tab", () => {
    expect(spaceRoute(["flows", "f1"])).toEqual({ kind: "workspace" });
    expect(spaceRoute(["flows"])).toEqual({ kind: "page", section: "flows", isSectionRoot: true });
  });
});

describe("phoneSections (decision 24)", () => {
  const ids = (sections: { id: string }[]) => sections.map((section) => section.id);

  it("keeps the content as tabs and lists what manages the space under Hantera ytan", () => {
    const space = makeSpace();
    const { tabs, manage } = phoneSections(spaceSections(space, canFor(space), "space-1"));
    expect(ids(tabs)).toEqual(["overview", "assistants", "apps", "knowledge"]);
    expect(ids(manage)).toEqual(["members", "settings", "skills"]);
  });

  it("keeps flows among the tabs, beside the apps, where the tenant has them", () => {
    const space = makeSpace();
    const { tabs, manage } = phoneSections(
      spaceSections(space, canFor(space), "space-1", { flows: true })
    );
    expect(ids(tabs)).toEqual(["overview", "assistants", "apps", "flows", "knowledge"]);
    expect(ids(manage)).toEqual(["members", "settings", "skills"]);
  });

  it("lists only what the user may manage", () => {
    const space = makeSpace({
      overrides: { personal: true, members: { items: [], count: 0, permissions: [] } },
      permissions: ["read"]
    });
    const { manage } = phoneSections(spaceSections(space, canFor(space), "personal"));
    expect(ids(manage)).toEqual(["skills"]);
  });

  it("keeps every tab of a space without Översikt, the organisation space (F4)", () => {
    const space = makeSpace({ overrides: { organization: true } });
    const { tabs, manage } = phoneSections(spaceSections(space, canFor(space), "organization"));
    expect(ids(tabs)).toEqual(["knowledge", "skills", "settings"]);
    expect(manage).toEqual([]);
  });
});

describe("spaceNavGroups", () => {
  const ids = (groups: ReturnType<typeof spaceNavGroups>) =>
    groups.map((group) => group.map((item) => item.id));

  // Svelte's SpaceMenu.svelte: personal Chatt, a divider, the content, a divider, the management.
  it("starts the personal space with Chatt, then its sections", () => {
    const space = makeSpace({
      permissions: ["read"],
      overrides: { personal: true, members: { items: [], count: 0, permissions: [] } }
    });
    const groups = spaceNavGroups(space, canFor(space), "personal");
    expect(ids(groups)).toEqual([
      ["chat"],
      ["overview", "assistants", "apps", "knowledge", "skills"]
    ]);
    expect(groups[0]?.[0]?.href).toBe("/spaces/personal/chat?tab=chat");
  });

  it("sets members and settings apart in a shared space", () => {
    const space = makeSpace();
    expect(ids(spaceNavGroups(space, canFor(space), "space-1"))).toEqual([
      ["overview", "assistants", "apps", "knowledge", "skills"],
      ["members", "settings"]
    ]);
  });

  it("lists the flows beside the apps where the tenant has them", () => {
    const space = makeSpace();
    expect(ids(spaceNavGroups(space, canFor(space), "space-1", { flows: true }))[0]).toEqual([
      "overview",
      "assistants",
      "apps",
      "flows",
      "knowledge",
      "skills"
    ]);
  });

  it("keeps settings with the content in the organisation space, which has no members", () => {
    const space = makeSpace({ overrides: { organization: true } });
    expect(ids(spaceNavGroups(space, canFor(space), "organization"))).toEqual([
      ["knowledge", "skills", "settings"]
    ]);
  });

  it("drops empty groups", () => {
    const space = makeSpace({
      resourcePermissions: [],
      skillPermissions: [],
      permissions: ["read"]
    });
    expect(ids(spaceNavGroups(space, canFor(space), "space-1"))).toEqual([["overview"]]);
  });
});
