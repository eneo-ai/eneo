import { EneoError } from "../client/client.js";
import assert from "node:assert/strict";
import { describe, it, mock } from "node:test";
import { VisitorSession, storageKey } from "./visitor-session.js";
const RENEWAL_WINDOW_MS = 30 * 60 * 1000; // 15 minutes of validity plus 15 minutes of grace.

class MemoryStorage {
  store = new Map();
  getItem(key) {
    return this.store.get(key) ?? null;
  }
  setItem(key, value) {
    this.store.set(key, value);
  }
  removeItem(key) {
    this.store.delete(key);
  }
}
function rejected(status) {
  return new EneoError("nope", "SERVER", status, 0);
}
function setup(options = {}) {
  let now = 1_000_000;

  const createVisitorSession = mock.fn(async ({ previousToken, visitorId, altcha }) => ({
    token: `tok-${createVisitorSession.mock.callCount() + 1}${previousToken ? "-rot" : ""}${altcha ? "-pow" : ""}`,
    expires_in: 900,
    visitor_id: visitorId ?? "visitor-1",
    visitor_key: "key-1"
  }));
  const client = { createVisitorSession };
  const solve = mock.fn(async () => "payload");
  const storage = options.storage ?? new MemoryStorage();
  const session = new VisitorSession({
    client,
    config: {
      public_id: "wgt_x",
      bot_protection: options.botProtection ?? "altcha",
      token_grace_seconds: options.graceSeconds ?? 900
    },
    solve,
    storage,
    now: () => now
  });
  return { session, createVisitorSession, solve, storage, advance: (ms) => (now += ms) };
}
describe("VisitorSession", () => {
  for (const graceSeconds of [0, 60, 1800]) {
    it(`respects the current server window of ${graceSeconds}s on reload, including its cutoff`, async () => {
      for (const delta of [-1, 0, 1]) {
        const { session, storage } = setup();
        await session.ensureToken();
        session.rememberSession("previous");
        const reopened = setup({ storage, graceSeconds, botProtection: "none" });
        reopened.advance((900 + graceSeconds) * 1000 + delta);
        const load = mock.fn(async () => {});
        assert.equal(
          await reopened.session.restoreConversation(load),
          delta < 0 ? "restored" : "gone"
        );
        assert.equal(load.mock.callCount(), delta < 0 ? 1 : 0);
        if (delta >= 0) {
          assert.equal(reopened.createVisitorSession.mock.callCount(), 0);
          await reopened.session.ensureToken();
          assert.deepEqual(reopened.createVisitorSession.mock.calls[0].arguments, [
            { visitorId: "visitor-1", visitorKey: "key-1" }
          ]);
          assert.equal(setup({ storage }).session.sessionId, null);
        }
      }
    });
  }

  it("does not restore when a rejected rotation crosses the configured cutoff", async () => {
    const { session, advance, createVisitorSession } = setup({
      graceSeconds: 60,
      botProtection: "none"
    });
    await session.ensureToken();
    session.rememberSession("previous");
    advance(960_000 - 1);
    createVisitorSession.mock.mockImplementationOnce(async () => {
      advance(1);
      throw rejected(401);
    });
    const load = mock.fn(async () => {});
    assert.equal(await session.restoreConversation(load), "gone");
    assert.equal(load.mock.callCount(), 0);
    assert.equal(session.sessionId, null);
    assert.equal(session.visitorId, "visitor-1");
  });

  for (const error of [new TypeError("offline"), rejected(429), rejected(503)]) {
    it(`keeps the previous conversation through ${error.status ?? "offline"} until retry`, async () => {
      const { session, storage } = setup();
      await session.ensureToken();
      session.rememberSession("previous");
      assert.equal(
        await session.restoreConversation(async () => {
          throw error;
        }),
        "retry"
      );
      const reopened = setup({ storage }).session;
      const load = mock.fn(async () => {});
      assert.equal(await reopened.restoreConversation(load), "restored");
      assert.deepEqual(load.mock.calls[0].arguments, ["previous"]);
    });
  }

  it("only forgets a missing conversation when ownership is definitively denied", async () => {
    const { session } = setup();
    await session.ensureToken();
    session.rememberSession("previous");
    const denied = (code) => async () => {
      throw new EneoError("no", "RESPONSE", 404, 0, { detail: { code } });
    };
    assert.equal(await session.restoreConversation(denied("widget_not_active")), "unavailable");
    assert.equal(session.sessionId, "previous");
    assert.equal(await session.restoreConversation(denied("session_not_owned")), "gone");
    assert.equal(session.sessionId, null);
  });

  it("recovers after a rejected token and failed renewal, but never loads another visitor's chat", async () => {
    const { session, storage, createVisitorSession } = setup();
    await session.ensureToken();
    session.rememberSession("previous");
    createVisitorSession.mock.mockImplementationOnce(async () => {
      throw rejected(503);
    });
    assert.equal(
      await session.restoreConversation(async () => {
        throw rejected(401);
      }),
      "retry"
    );
    const reopened = setup({ storage });
    assert.equal(reopened.session.canRestore, true);
    reopened.createVisitorSession.mock.mockImplementationOnce(async () => ({
      visitor_id: "another-visitor",
      visitor_key: "other-key",
      token: "other",
      expires_in: 900
    }));
    const load = mock.fn(async () => {});
    assert.equal(await reopened.session.restoreConversation(load), "gone");
    assert.equal(load.mock.callCount(), 0);
    assert.equal(reopened.session.sessionId, null);
  });
  it("ignores incomplete storage instead of reusing a partial visitor identity", async () => {
    const { session, storage } = setup();
    await session.ensureToken();
    session.rememberSession("previous");
    const key = storageKey("wgt_x");
    const saved = JSON.parse(storage.getItem(key));
    for (const field of Object.keys(saved)) {
      storage.setItem(key, JSON.stringify({ ...saved, [field]: undefined }));
      const reopened = setup({ storage });
      assert.equal(reopened.session.visitorId, null);
      assert.equal(reopened.session.sessionId, null);
      await reopened.session.ensureToken();
      assert.deepEqual(reopened.createVisitorSession.mock.calls[0].arguments, [
        { altcha: "payload" }
      ]);
    }
  });

  it("has no identity and stores nothing until a token is needed", () => {
    const { session, storage } = setup();
    assert.deepStrictEqual(session.hasIdentity, false);
    assert.strictEqual(session.token, null);
    assert.deepStrictEqual(storage.store.size, 0);
  });
  it("solves the challenge for a new visitor and persists the result", async () => {
    const { session, createVisitorSession, solve, storage } = setup();
    const token = await session.ensureToken();
    assert.deepStrictEqual(token, "tok-1-pow");
    assert.equal(solve.mock.callCount(), 1);
    assert.deepStrictEqual(createVisitorSession.mock.calls.at(-1).arguments, [
      { altcha: "payload" }
    ]);
    assert.partialDeepStrictEqual(JSON.parse(storage.getItem(storageKey("wgt_x"))), {
      visitor_id: "visitor-1",
      visitor_key: "key-1",
      token: "tok-1-pow"
    });
    assert.deepStrictEqual(session.hasIdentity, true);
  });
  it("reuses a valid token and shares one mint between concurrent callers", async () => {
    const { session, createVisitorSession } = setup();
    const [a, b] = await Promise.all([session.ensureToken(), session.ensureToken()]);
    assert.deepStrictEqual(a, b);
    assert.equal(createVisitorSession.mock.callCount(), 1);
    assert.deepStrictEqual(await session.ensureToken(), a);
    assert.equal(createVisitorSession.mock.callCount(), 1);
  });
  it("rotates silently with the previous token when it is near or past expiry", async () => {
    const { session, createVisitorSession, solve, advance } = setup();
    await session.ensureToken();
    advance(900 * 1000 - 5_000); // inside the 30 s margin
    const rotated = await session.ensureToken();
    assert.deepStrictEqual(rotated, "tok-2-rot");
    assert.deepStrictEqual(createVisitorSession.mock.calls.at(-1).arguments, [
      { previousToken: "tok-1-pow" }
    ]);
    assert.equal(solve.mock.callCount(), 1);
  });
  it("falls back to a new proof of work when rotation is rejected as stale", async () => {
    const { session, createVisitorSession, solve, advance } = setup();
    await session.ensureToken();
    advance(20 * 60 * 1000);
    createVisitorSession.mock.mockImplementationOnce(async () => {
      throw rejected(401);
    });
    const token = await session.ensureToken();
    assert.deepStrictEqual(token, "tok-3-pow");
    assert.equal(solve.mock.callCount(), 2);
    // The visitor id is carried over so continuity survives the re-challenge.
    assert.deepStrictEqual(createVisitorSession.mock.calls.at(-1).arguments, [
      {
        altcha: "payload",
        visitorId: "visitor-1",
        visitorKey: "key-1"
      }
    ]);
  });
  it("restores the same conversation when a fresh token arrives just before expiry", async () => {
    const { session, advance } = setup();
    await session.ensureToken();
    session.rememberSession("previous");
    session.invalidate();
    advance(RENEWAL_WINDOW_MS - 1);
    const load = mock.fn(async () => {});
    assert.equal(await session.restoreConversation(load), "restored");
    assert.deepEqual(load.mock.calls[0].arguments, ["previous"]);
  });

  it("never extends the automatic restore window after a rejected token", async () => {
    const { session, advance } = setup();
    await session.ensureToken();
    session.rememberSession("previous");
    session.invalidate();
    assert.equal(session.canRestore, true);
    advance(RENEWAL_WINDOW_MS);
    assert.equal(session.canRestore, false);
    const load = mock.fn(async () => {});
    assert.equal(await session.restoreConversation(load), "gone");
    assert.equal(load.mock.callCount(), 0);
  });

  for (const retry of [true, false]) {
    it(`does not reopen an expired chat after a refused first question ${retry ? "with" : "without"} retry`, async () => {
      const { session, storage, advance } = setup();
      await session.ensureToken();
      session.rememberSession("previous");
      assert.equal(
        await session.restoreConversation(async () => {
          throw rejected(503);
        }),
        "retry"
      );

      advance(RENEWAL_WINDOW_MS);
      const load = mock.fn(async () => {});
      if (retry) {
        assert.equal(await session.restoreConversation(load), "gone");
        assert.equal(session.sessionId, null);
      }

      // The visitor gets a fresh token. A refused question supplies no new session id.
      await session.ensureToken();
      const reopened = setup({ storage });
      reopened.advance(RENEWAL_WINDOW_MS);
      assert.equal(reopened.session.visitorId, "visitor-1");
      assert.equal(reopened.session.hasIdentity, true);
      assert.equal(await reopened.session.restoreConversation(load), "gone");
      assert.equal(load.mock.callCount(), 0);
    });
  }

  it("does not rotate a token that is past the grace window", async () => {
    const { session, createVisitorSession, solve, advance } = setup();
    await session.ensureToken();
    advance(3 * 60 * 60 * 1000);
    assert.deepStrictEqual(session.hasIdentity, false);
    await session.ensureToken();
    assert.deepStrictEqual(createVisitorSession.mock.calls.at(-1).arguments, [
      {
        altcha: "payload",
        visitorId: "visitor-1",
        visitorKey: "key-1"
      }
    ]);
    assert.equal(solve.mock.callCount(), 2);
  });
  it("skips the challenge when the widget has bot protection off", async () => {
    const { session, createVisitorSession, solve } = setup({ botProtection: "none" });
    await session.ensureToken();
    assert.equal(solve.mock.callCount(), 0);
    assert.deepStrictEqual(createVisitorSession.mock.calls.at(-1).arguments, [{}]);
  });
  it("solves a newly required challenge without reloading an open widget", async () => {
    const { session, createVisitorSession, solve } = setup({ botProtection: "none" });
    createVisitorSession.mock.mockImplementationOnce(async () => {
      throw new EneoError("required", "RESPONSE", 400, 0, {
        detail: { code: "challenge_required" }
      });
    });
    await session.ensureToken();
    assert.deepStrictEqual(createVisitorSession.mock.calls[0].arguments, [{}]);
    assert.deepStrictEqual(createVisitorSession.mock.calls[1].arguments, [{ altcha: "payload" }]);
    assert.equal(solve.mock.callCount(), 1);
  });
  it("restores a remembered session from storage and can be invalidated", async () => {
    const storage = new MemoryStorage();
    const first = setup({ storage });
    await first.session.ensureToken();
    first.session.rememberSession("sess-1");
    const second = setup({ storage });
    assert.deepStrictEqual(second.session.sessionId, "sess-1");
    assert.deepStrictEqual(second.session.visitorId, "visitor-1");
    assert.deepStrictEqual(second.session.hasIdentity, true);
    second.session.invalidate();
    assert.deepStrictEqual(second.session.token, "");
    assert.deepStrictEqual(second.session.hasIdentity, false);
    assert.deepStrictEqual(second.session.sessionId, "sess-1");
    await second.session.ensureToken();
    assert.deepEqual(second.createVisitorSession.mock.calls.at(-1).arguments, [
      {
        altcha: "payload",
        visitorId: "visitor-1",
        visitorKey: "key-1"
      }
    ]);
    second.session.clear();
    assert.deepStrictEqual(storage.store.size, 0);
  });
  it("survives corrupt storage", () => {
    const storage = new MemoryStorage();
    storage.setItem(storageKey("wgt_x"), "{not json");
    const { session } = setup({ storage });
    assert.strictEqual(session.token, null);
  });
  it("keeps the chat usable and clears its identity when storage access is revoked", async () => {
    const storage = new MemoryStorage();
    const { session } = setup({ storage });
    await session.ensureToken();
    storage.setItem = () => {
      throw new Error("Storage blocked");
    };
    storage.removeItem = () => {
      throw new Error("Storage blocked");
    };
    assert.doesNotThrow(() => session.rememberSession("s1"));
    assert.equal(session.sessionId, "s1");
    assert.doesNotThrow(() => session.clear());
    assert.equal(session.token, null);
    assert.equal(session.hasIdentity, false);
    assert.equal(session.sessionId, null);
  });
  it("uses a preview token as is and never stores or rotates it", async () => {
    const storage = new MemoryStorage();
    const createVisitorSession = mock.fn();
    const session = new VisitorSession({
      client: { createVisitorSession },
      config: { public_id: "wgt_x", bot_protection: "altcha", token_grace_seconds: 900 },
      solve: mock.fn(),
      storage,
      fixedToken: "preview-token"
    });
    assert.deepStrictEqual(session.isPreview, true);
    assert.deepStrictEqual(session.token, "preview-token");
    assert.deepStrictEqual(await session.ensureToken(), "preview-token");
    assert.deepStrictEqual(session.hasIdentity, false);
    session.rememberSession("s1");
    assert.equal(createVisitorSession.mock.callCount(), 0);
    assert.deepStrictEqual(storage.store.size, 0);
  });
});
