import { afterEach, describe, expect, test, vi } from "vitest";

const environment = vi.hoisted(() => ({ browser: false }));
vi.mock("$app/environment", () => environment);

import { load } from "./+layout";

afterEach(() => {
  vi.unstubAllGlobals();
});

const ACTIVE_PATH = "/api/v1/operational-messages/active/";

function event(fetch: typeof globalThis.fetch) {
  const request: Pick<Parameters<typeof load>[0], "depends" | "url" | "fetch" | "data"> = {
    depends: vi.fn(),
    url: new URL("https://eneo.example/dashboard"),
    fetch,
    data: {
      tokens: { id_token: "token", access_token: null },
      environment: {
        baseUrl: "https://backend.example",
        authUrl: undefined,
        integrationRequestFormUrl: undefined,
        helpCenterUrl: "https://eneo.example/help",
        newAppUrl: undefined,
        frontendVersion: "test",
        gitInfo: undefined
      },
      featureFlags: {
        newAuth: false,
        showHelpCenter: false,
        showNewAppBanner: false,
        federationStatus: {
          has_single_tenant_federation: false,
          has_multi_tenant_federation: false,
          has_global_oidc_config: false,
          tenant_count: 0
        }
      }
    }
  };
  return request as Parameters<typeof load>[0];
}

function requestPath(input: Parameters<typeof globalThis.fetch>[0]) {
  const url = input instanceof Request ? input.url : String(input);
  return new URL(url).pathname;
}

describe("operational messages in the app layout", () => {
  test("loads the active messages for the banner", async () => {
    const banner = {
      id: "message-1",
      message: "Planned maintenance tonight",
      severity: "warning",
      starts_at: "2026-11-18T10:00:00Z",
      ends_at: null
    };
    const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async (input) => {
      if (requestPath(input) === ACTIVE_PATH) return Response.json({ items: [banner], count: 1 });
      return Response.json({});
    });

    const app = await load(event(fetch));

    expect(app.operationalMessages).toEqual([banner]);
  });

  test("a failed request shows no messages and does not break the layout", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async (input) => {
      if (requestPath(input) === ACTIVE_PATH) {
        return Response.json({ message: "Internal error" }, { status: 500 });
      }
      return Response.json({});
    });

    const app = await load(event(fetch));

    expect(app.operationalMessages).toEqual([]);
    expect(app.user).toBeDefined();
  });
});
