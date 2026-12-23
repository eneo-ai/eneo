import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { viteRoutePaths } from "../../scripts/vite-route-paths.mjs";
import { ROUTES, SKIP_BUDGET, skipped, routesForWalk } from "../../tests/responsive-routes";

const appDir = path.resolve(import.meta.dirname, "../..");
const routes: string[] = viteRoutePaths(
  readFileSync(path.join(appDir, "src/routeTree.gen.ts"), "utf8")
);

it("reads route paths with parameters, splats and index slashes normalized", () => {
  const tree = (routes: string[]) =>
    `export interface FileRoutesByFullPath {\n${routes.map((route) => `  ${JSON.stringify(route)}: unknown`).join("\n")}\n}\n`;
  expect(
    viteRoutePaths(
      tree(["/dashboard/$assistantId/{-$sessionId}", "/invite/$", "/account", "/account/"])
    )
  ).toEqual(["/dashboard/$/*", "/invite/*", "/account"]);
  expect(() => viteRoutePaths("export const routes = []")).toThrow("Missing FileRoutesByFullPath");
});

// The responsive contract (tests/responsive-contract.spec.ts) walks this list:
// a screen it does not know about is a screen nobody checked on a phone.
describe("the responsive contract's routes", () => {
  it("names every route of the app, and no route that is gone", () => {
    const listed = Object.keys(ROUTES);
    expect(routes.filter((route) => !listed.includes(route))).toEqual([]);
    expect(listed.filter((route) => !routes.includes(route))).toEqual([]);
  });

  it("explains every route it does not open, and opens no more than it has to leave", () => {
    for (const [route, entry] of skipped()) {
      expect("skip" in entry && entry.skip.length > 20, route).toBe(true);
    }
    expect(skipped().length).toBeLessThanOrEqual(SKIP_BUDGET);
  });
});

describe("PR route walks", () => {
  it("uses the complete inventory by default and rejects unknown scopes", () => {
    expect(routesForWalk("")).toEqual(ROUTES);
    expect(() => routesForWalk("typo")).toThrow("Unknown E2E walk scope");
  });

  it("adds affected screens to the ten core routes only on the sampled walks", () => {
    const core = Object.keys(routesForWalk("minimal"));
    expect(core).toHaveLength(10);
    expect(core).toEqual(
      expect.arrayContaining([
        "/login",
        "/dashboard",
        "/spaces/list",
        "/spaces/$/chat",
        "/spaces/$/assistants/$/edit",
        "/admin/users",
        "/account/password",
        "/admin/api-keys",
        "/spaces/$/knowledge/collections/$",
        "/dashboard/app/$/results/$"
      ])
    );
    expect(Object.keys(routesForWalk("skills,chat"))).toEqual(
      expect.arrayContaining([...core, "/admin/skills", "/dashboard/$/*"])
    );
    expect(() => routesForWalk("skills,typo")).toThrow("Unknown E2E walk scope");
    expect(routesForWalk("")).toHaveProperty("/admin/modules");
  });

  it.each([
    ["account", "/account/appearance"],
    ["assistants", "/spaces/$/assistants/$/widget"],
    ["admin", "/admin/models"],
    ["apps", "/spaces/$/apps/$/edit"],
    ["spaces", "/spaces/$/settings"],
    ["widget", "/embed/$"],
    ["chat", "/dashboard/$/*"],
    ["dashboard", "/dashboard/app/$/results/$"],
    ["knowledge", "/spaces/$/knowledge/collections/$"],
    ["skills", "/spaces/$/skills/new"],
    ["skills", "/admin/skills"],
    ["whats-new", "/whats-new"]
  ])("keeps core screens and %s routes including %s", (scope, affected) => {
    const routes = Object.entries(routesForWalk(scope))
      .filter(([, entry]) => !("skip" in entry))
      .map(([route]) => route);
    expect(routes).toEqual(
      expect.arrayContaining(["/login", "/spaces/list", "/spaces/$/chat", "/admin/users", affected])
    );
    expect(routes).not.toContain("/admin/modules");
    // Prevent an accidental prefix match from turning the sample into a full walk.
    expect(routes.length).toBeLessThanOrEqual(16);
  });
});
