import { EneoError } from "@eneo/eneo-js";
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
const listeners = () => process.listeners("unhandledRejection");
const before = listeners();
/** What the server has added to what the test runner listens with. */
const added = () => listeners().filter((listener) => !before.includes(listener));

describe("init", () => {
  beforeEach(() => {
    state.building = false;
    state.dev = false;
    setEnv({ ENEO_BACKEND_URL: "https://eneo.example.com" });
  });

  afterEach(() => {
    for (const listener of added()) process.off("unhandledRejection", listener);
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

  it("keeps the server running, and logs it, when nothing handles a failure", async () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    const failure = new EneoError(
      "App not found",
      "RESPONSE",
      404,
      9000,
      { message: "App not found", input: "from the answer" },
      { endpoint: "/api/v1/apps/a1/" },
      new Headers({ "x-trace-id": TRACE_ID })
    );
    await init();

    // Node ends the process unless somebody listens.
    expect(added()).toHaveLength(1);
    expect(() => added()[0](failure, Promise.resolve())).not.toThrow();

    expect(logged).toHaveBeenCalledExactlyOnceWith("unhandled rejection", {
      status: 404,
      code: 9000,
      message: "App not found",
      traceId: TRACE_ID,
      stack: failure.stack
    });
  });

  it("lets such a failure end a development server, so that it is noticed", async () => {
    state.dev = true;

    await init();

    expect(added()).toEqual([]);
  });
});
