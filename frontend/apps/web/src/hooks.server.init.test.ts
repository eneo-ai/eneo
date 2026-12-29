import { createEneo, EneoError } from "@eneo/eneo-js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  building: false,
  dev: false,
  privateEnv: {} as Record<string, string>,
  publicEnv: {} as Record<string, string>
}));

vi.mock("$app/environment", () => ({
  browser: false,
  version: "test",
  get dev() {
    return state.dev;
  },
  get building() {
    return state.building;
  }
}));
vi.mock("$env/dynamic/private", () => ({ env: state.privateEnv }));
vi.mock("$env/dynamic/public", () => ({ env: state.publicEnv }));

const { init } = await import("./hooks.server");

function setEnv(privateEnv: Record<string, string>, publicEnv: Record<string, string> = {}) {
  for (const key of Object.keys(state.privateEnv)) delete state.privateEnv[key];
  for (const key of Object.keys(state.publicEnv)) delete state.publicEnv[key];
  Object.assign(state.privateEnv, privateEnv);
  Object.assign(state.publicEnv, publicEnv);
}

const TRACE_ID = "0af7651916cd43dd8448eb211c80319c";
const PRIVATE = "patientlista.xlsx";
const FAILURES = ["unhandledRejection", "uncaughtException"];

/** Takes the test runner's own listeners away, so that failures end as they do in the server. */
function leaveFailuresToTheServer() {
  const events: NodeJS.EventEmitter = process;
  const runner = FAILURES.map((event) => ({ event, listeners: events.rawListeners(event) }));
  for (const event of FAILURES) events.removeAllListeners(event);
  return () => {
    for (const { event, listeners } of runner) {
      events.removeAllListeners(event);
      for (const listener of listeners) events.on(event, listener as () => void);
    }
  };
}

/** What would have ended the process: nothing, or the failure. */
const ended = () =>
  new Promise((resolve) => {
    process.once("uncaughtException", resolve);
    setTimeout(resolve, 50, undefined);
  });

const failedRequest = () =>
  new EneoError(
    // Of more lines than one, the last looking like a place in the code.
    `${PRIVATE} was not found\n    at ${PRIVATE}:12:34`,
    "RESPONSE",
    404,
    9000,
    { message: `${PRIVATE} was not found` },
    { endpoint: `GET@https://eneo.example.com/api/v1/apps/a1/?search=${PRIVATE}` },
    new Headers({ "x-trace-id": TRACE_ID })
  );

describe("init", () => {
  let returnFailures: () => void;

  beforeEach(() => {
    state.building = false;
    state.dev = false;
    setEnv({ ENEO_BACKEND_URL: "https://eneo.example.com" });
    returnFailures = leaveFailuresToTheServer();
  });

  afterEach(() => {
    returnFailures();
    vi.restoreAllMocks();
  });

  it("starts with a configured environment", () => {
    expect(() => init()).not.toThrow();
  });

  it("refuses to start when only a removed backend URL is set", () => {
    setEnv({ INTRIC_BACKEND_URL: "https://eneo.example.com" });

    expect(() => init()).toThrow(/Rename it to ENEO_BACKEND_URL/);
  });

  it("checks the public variables too", () => {
    setEnv(
      { ENEO_BACKEND_URL: "https://eneo.example.com" },
      { PUBLIC_INTRIC_BACKEND_URL: "https://eneo.example.com" }
    );

    expect(() => init()).toThrow(/Rename it to PUBLIC_ENEO_BACKEND_URL/);
  });

  it("does not check the environment during the build", () => {
    state.building = true;
    setEnv({});

    expect(() => init()).not.toThrow();
  });

  it("keeps the server running when a page did not wait for a request that failed", async () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    await init();
    const failure = failedRequest();

    void Promise.reject(failure);

    expect(await ended()).toBeUndefined();
    // Where it failed, and nothing of what the answer said.
    expect(logged).toHaveBeenCalledExactlyOnceWith("unhandled request failure", {
      endpoint: "GET@https://eneo.example.com/api/v1/apps/a1/",
      stage: "RESPONSE",
      status: 404,
      code: 9000,
      traceId: TRACE_ID,
      cause: undefined,
      stack: expect.stringMatching(/^\n {4}at .*hooks\.server\.init\.test\.ts/)
    });
    expect(JSON.stringify(logged.mock.calls)).not.toContain(PRIVATE);
  });

  it.each([
    ["ECONNREFUSED", "ECONNREFUSED"],
    [`ECONNREFUSED ${PRIVATE}`, undefined],
    [undefined, undefined]
  ])(
    "logs only a recognised connection code (%s) from a custom transport",
    async (code, expected) => {
      const logged = vi.spyOn(console, "error").mockImplementation(() => {});
      await init();
      const eneo = createEneo({
        baseUrl: "https://eneo.example.com",
        fetch: async (_url, init) => {
          const cause = Object.assign(new Error(String(init?.body)), { code });
          throw new TypeError("fetch failed", { cause });
        }
      });

      void eneo.apps.runs.create({ app: { id: "a1" }, inputs: { text: PRIVATE, files: [] } });

      expect(await ended()).toBeUndefined();
      expect(logged).toHaveBeenCalledExactlyOnceWith(
        "unhandled request failure",
        expect.objectContaining({ stage: "CONNECTION", cause: expected })
      );
      expect(JSON.stringify(logged.mock.calls)).not.toContain(PRIVATE);
    }
  );

  it("ends the server, as Node does, for anything else that nothing handles", async () => {
    await init();
    const failure = new TypeError("not a request");

    void Promise.reject(failure);

    expect(await ended()).toBe(failure);
  });

  it("ends a development server for such a request too, so that it is noticed", async () => {
    state.dev = true;
    await init();
    const failure = failedRequest();

    void Promise.reject(failure);

    expect(await ended()).toBe(failure);
  });
});
