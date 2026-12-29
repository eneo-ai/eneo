import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { inspect } from "node:util";
import { createClient, EneoError } from "./client.js";

/** A backend that records the address it was asked for and answers `{}`. */
function recordingClient() {
  /** @type {string[]} */
  const requested = [];
  const client = createClient({
    baseUrl: "https://eneo.example.se",
    fetch: async (input) => {
      requested.push(String(input));
      return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
    }
  });
  return { client, requested };
}

describe("path parameters", () => {
  it("keeps a value with a slash and dot segments inside its own path segment", async () => {
    const { client, requested } = recordingClient();
    await client.fetch("/api/v1/widgets/{public_id}/config/", {
      method: "get",
      params: { path: { public_id: "wgt_x/../../foo" } }
    });
    // Unencoded, `url.pathname = …` would normalise the dots away and the
    // request would reach /api/v1/foo/config/ instead.
    assert.deepStrictEqual(requested, [
      "https://eneo.example.se/api/v1/widgets/wgt_x%2F..%2F..%2Ffoo/config/"
    ]);
  });

  for (const value of [".", ".."]) {
    it(`refuses ${JSON.stringify(value)}, a dot segment however it is encoded`, async () => {
      const { client, requested } = recordingClient();
      await assert.rejects(
        client.fetch("/api/v1/widgets/{public_id}/config/", {
          method: "get",
          params: { path: { public_id: value } }
        }),
        new RegExp(`Path parameter "public_id" .* cannot be "${value.replaceAll(".", "\\.")}"`)
      );
      assert.deepStrictEqual(requested, []);
    });
  }

  it("leaves an ordinary identifier as it is", async () => {
    const { client, requested } = recordingClient();
    await client.fetch("/api/v1/widgets/{public_id}/config/", {
      method: "get",
      params: { path: { public_id: "wgt_0123456789abcdefABCDEF" } }
    });
    assert.deepStrictEqual(requested, [
      "https://eneo.example.se/api/v1/widgets/wgt_0123456789abcdefABCDEF/config/"
    ]);
  });
});

describe("an answer that is not JSON", () => {
  // What a proxy sends while the backend is away, or a login page in its place.
  const markup = "<html><head><title>502 Bad Gateway</title></head></html>";

  for (const status of [200, 422, 502]) {
    it(`fails without its text in the message, with status ${status}`, async () => {
      const client = createClient({
        baseUrl: "https://eneo.example.se",
        fetch: async () => new Response(markup, { status })
      });

      await assert.rejects(client.fetch("/api/v1/apps/", { method: "get" }), (error) => {
        assert.ok(error instanceof EneoError);
        assert.equal(error.status, status);
        assert.equal(error.message, "The answer could not be read as JSON.");
        assert.equal(error.getReadableMessage(), "", "the caller says it in its own language");
        assert.ok(!inspect(error).includes("Bad Gateway"), "nor anywhere else that is logged");
        return true;
      });
    });
  }
});

describe("a request that is not valid", () => {
  const refusals = {
    "names what is wrong with a field": [
      { detail: [{ loc: ["body", "name"], type: "missing", msg: "Field required" }] },
      "Field required"
    ],
    "gives the backend's own reason": [
      { message: "The end date is before the start date", eneo_error_code: 0 },
      "The end date is before the start date"
    ],
    "gives a reason that is only a text": [
      { detail: "Invalid action type: 'x'" },
      "Invalid action type: 'x'"
    ],
    "has no words of its own when none came": [{ detail: [] }, ""]
  };

  for (const [name, [body, message]] of Object.entries(refusals)) {
    it(name, async () => {
      const client = createClient({
        baseUrl: "https://eneo.example.se",
        fetch: async () => Response.json(body, { status: 422 })
      });

      await assert.rejects(client.fetch("/api/v1/apps/", { method: "get" }), (error) => {
        assert.ok(error instanceof EneoError);
        assert.equal(error.getReadableMessage(), message);
        return true;
      });
    });
  }
});

describe("a failure without words for the user", () => {
  const refused = new TypeError("fetch failed", { cause: new Error("connect ECONNREFUSED") });
  const failures = {
    "the server cannot be reached": () => Promise.reject(refused),
    "the server fails": async () => Response.json({ detail: "a secret" }, { status: 500 }),
    "the answer says nothing": async () => new Response("", { status: 404 }),
    "something else than an error is thrown": () => Promise.reject("stopped")
  };

  for (const [name, fetch] of Object.entries(failures)) {
    it(`leaves it to the caller to say so when ${name}`, async () => {
      const client = createClient({ baseUrl: "https://eneo.example.se", fetch });

      await assert.rejects(client.fetch("/api/v1/apps/", { method: "get" }), (error) => {
        assert.ok(error instanceof EneoError);
        assert.equal(error.getReadableMessage(), "");
        assert.notEqual(error.message, "", "for the log");
        return true;
      });
    });
  }

  it("only keeps recognised network codes, even when a transport supplies a message", async () => {
    // Both addresses of a server refused: Node then has a code, and no words.
    const bothRefused = Object.assign(new AggregateError([]), { code: "ECONNREFUSED" });
    for (const [cause, networkCode] of [
      [refused.cause, undefined],
      [{ code: "ECONNRESET", message: "private" }, "ECONNRESET"],
      [{ code: "ECONNRESET private" }, undefined],
      [bothRefused, "ECONNREFUSED"],
      [undefined, undefined]
    ]) {
      const client = createClient({
        baseUrl: "https://eneo.example.se",
        fetch: () => Promise.reject(new TypeError("fetch failed", { cause }))
      });
      await assert.rejects(client.fetch("/api/v1/apps/", { method: "get" }), { networkCode });
    }
  });
});
