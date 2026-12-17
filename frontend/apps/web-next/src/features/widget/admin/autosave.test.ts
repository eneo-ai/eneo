import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiErrorFromResponse } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { Autosave, WidgetAutosave, type Widget } from "./autosave";
import { widgetFieldErrors } from "./errors";

type WidgetPolicy = Schema<"WidgetPolicyPublic">;
type WidgetPolicyUpdate = Schema<"WidgetPolicyUpdate">;

const t = (key: string) => key;
/** The editor's autosave as the page wires it: refusals pinned to their fields. */
const options = (delay?: number) => ({
  delay,
  fieldErrors: (error: unknown) => widgetFieldErrors(error, t)
});

function widget(overrides: Partial<Widget> = {}): Widget {
  return {
    id: "w1",
    name: "Chatt",
    texts: { title: "", welcome: "" },
    theme: { primary_color: "#1F4E79", radius: 12 },
    limits: { daily_token_budget: 1000 },
    privacy: { retention_days: 30 },
    status: "draft",
    token_generation: 0,
    show_sources: true,
    show_tool_activity: true,
    show_specialist_answers: false,
    revision: 0,
    allowed_origins: [],
    ...overrides
  } as unknown as Widget;
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("WidgetAutosave", () => {
  it("sends the last saved revision on each update", async () => {
    const save = vi.fn(async (update) => widget({ ...update, revision: update.revision + 1 }));
    const autosave = new WidgetAutosave(widget({ revision: 4 }), save);
    autosave.patch({ name: "First" });
    await autosave.flush();
    autosave.patch({ name: "Second" });
    await autosave.flush();
    expect(save).toHaveBeenNthCalledWith(1, { name: "First", revision: 4 });
    expect(save).toHaveBeenNthCalledWith(2, { name: "Second", revision: 5 });
  });

  it("stops automatic saves on a conflict until the user reloads", async () => {
    let reject!: (reason: Error) => void;
    const save = vi.fn(
      () =>
        new Promise<Widget>((_, rejectSave) => {
          reject = rejectSave;
        })
    );
    const autosave = new WidgetAutosave(widget(), save, options(10));
    autosave.patch({ name: "A" });
    const flushing = autosave.flush();
    autosave.patch({ name: "B" });
    reject(apiErrorFromResponse(new Response(null, { status: 409 }), { detail: "Conflict" }));
    await flushing;
    await autosave.retry();
    autosave.patch({ name: "C" });
    await vi.runAllTimersAsync();
    expect(save).toHaveBeenCalledTimes(1);
    expect(autosave.status).toBe("conflict");
    expect(autosave.widget.name).toBe("C");
    expect(autosave.hasPending).toBe(true);
    autosave.reload(widget({ revision: 3, status: "paused" }));
    expect(autosave.status).toBe("idle");
    expect(autosave.hasPending).toBe(false);
    expect(autosave.widget.revision).toBe(3);
  });

  it("does not replace a newer pause response with an older save response", async () => {
    let resolve!: (value: Widget) => void;
    const autosave = new WidgetAutosave(
      widget({ status: "active" }),
      () =>
        new Promise<Widget>((resolveSave) => {
          resolve = resolveSave;
        })
    );
    autosave.patch({ name: "Changed" });
    const flushing = autosave.flush();
    autosave.replace(widget({ status: "paused", revision: 2, token_generation: 1 }));
    resolve(widget({ status: "active", revision: 1 }));
    await flushing;
    expect(autosave.widget.status).toBe("paused");
    expect(autosave.widget.token_generation).toBe(1);
    expect(autosave.widget.revision).toBe(2);
  });
  it("applies edits immediately and coalesces them into one save", async () => {
    const save = vi.fn(async (update) => widget({ ...update, token_generation: 1 }));
    const autosave = new WidgetAutosave(widget(), save, { delay: 100 });

    autosave.patch({ name: "Ny" });
    autosave.patch({ texts: { title: "Hej", welcome: "" } });
    expect(autosave.widget.name).toBe("Ny");
    expect(autosave.widget.texts.title).toBe("Hej");
    expect(save).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(100);
    expect(save).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledWith({
      revision: 0,
      name: "Ny",
      texts: { title: "Hej", welcome: "" }
    });
    expect(autosave.status).toBe("saved");
    expect(autosave.widget.token_generation).toBe(1);
    expect(autosave.hasPending).toBe(false);
  });

  it("saves edits made during an in-flight save afterwards", async () => {
    let resolveFirst!: (value: Widget) => void;
    const save = vi
      .fn()
      .mockImplementationOnce(() => new Promise<Widget>((resolve) => (resolveFirst = resolve)))
      .mockImplementationOnce(async (update: Partial<Widget>) => widget(update));
    const autosave = new WidgetAutosave(widget(), save, options(10));

    autosave.patch({ name: "A" });
    await vi.advanceTimersByTimeAsync(10);
    expect(autosave.status).toBe("saving");
    // Nothing is queued, but closing the tab now would still lose "A".
    expect(autosave.hasPending).toBe(false);
    expect(autosave.unsaved).toBe(true);
    autosave.patch({ name: "B" });
    resolveFirst(widget({ name: "A" }));
    await vi.advanceTimersByTimeAsync(0);
    await vi.runAllTimersAsync();

    expect(save).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenLastCalledWith({ revision: 0, name: "B" });
    expect(autosave.widget.name).toBe("B");
    expect(autosave.unsaved).toBe(false);
  });

  it("keeps pending changes on failure so they can be retried", async () => {
    const save = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockImplementationOnce(async (update: Partial<Widget>) => widget(update));
    const autosave = new WidgetAutosave(widget(), save, options(10));

    autosave.patch({ name: "A" });
    await vi.advanceTimersByTimeAsync(10);
    expect(autosave.status).toBe("error");
    expect(autosave.hasPending).toBe(true);

    await autosave.retry();
    expect(save).toHaveBeenLastCalledWith({ revision: 0, name: "A" });
    expect(autosave.status).toBe("saved");
    expect(autosave.hasPending).toBe(false);
  });

  it("ignores both the answer and the failure of a save from before a reload", async () => {
    let fail!: (error: unknown) => void;
    const save = vi
      .fn()
      .mockImplementationOnce(() => new Promise<Widget>((_, reject) => (fail = reject)))
      .mockImplementation(async (update) => widget({ ...update, revision: update.revision + 1 }));
    const autosave = new WidgetAutosave(widget({ revision: 3 }), save, options(0));
    autosave.patch({ name: "Namn från A" });
    const stale = autosave.flush();
    // The page moved on to another widget while A's save was in flight.
    autosave.reload(widget({ id: "w2", revision: 10 }));
    fail(new Error("network"));
    await stale;
    expect(autosave.status).toBe("idle");

    autosave.patch({ theme: { radius: 4 } });
    await autosave.flush();
    expect(save).toHaveBeenLastCalledWith({ theme: { radius: 4 }, revision: 10 });
    expect(autosave.widget.name).not.toBe("Namn från A");
  });

  it("runs exclusive actions one at a time, each after the save before it", async () => {
    let finishSave!: (saved: Widget) => void;
    const save = vi.fn(() => new Promise<Widget>((resolve) => (finishSave = resolve)));
    const autosave = new WidgetAutosave(widget({ revision: 3 }), save, options(0));
    autosave.patch({ name: "Kaffe" });
    const seen: number[] = [];
    const pause = autosave.exclusive(async () => {
      seen.push(autosave.widget.revision);
      return widget({ name: "Kaffe", revision: 7, status: "paused" });
    });
    const reapply = autosave.exclusive(async () => {
      seen.push(autosave.widget.revision);
      return widget({ name: "Kaffe", revision: 8 });
    });
    await Promise.resolve();
    finishSave(widget({ name: "Kaffe", revision: 4 }));
    await Promise.all([pause, reapply]);
    // Reapply started only once the pause had returned its revision.
    expect(seen).toEqual([4, 7]);
    expect(autosave.widget.revision).toBe(8);
  });

  it("keeps unsaved edits when the widget is replaced by a lifecycle action", () => {
    const autosave = new WidgetAutosave(widget(), vi.fn(), { delay: 1000 });
    autosave.patch({ name: "Utkast" });
    autosave.replace(widget({ status: "active" }));
    expect(autosave.widget.status).toBe("active");
    expect(autosave.widget.name).toBe("Utkast");
  });
});

function refused(status: number, detail: unknown) {
  return apiErrorFromResponse(new Response(null, { status }), { detail });
}

describe("WidgetAutosave refusals", () => {
  it("holds a refused group back while every other edit keeps saving", async () => {
    const save = vi
      .fn()
      .mockRejectedValueOnce(
        refused(422, [
          { loc: ["body", "allowed_origins"], type: "value_error", msg: "Invalid value" }
        ])
      )
      .mockImplementation(async (update: Partial<Widget>) => widget(update));
    const autosave = new WidgetAutosave(widget(), save, options(10));

    autosave.patch({ allowed_origins: ["https://www.kommun.se/kontakt"] });
    autosave.patch({ name: "Kontakt" });
    await vi.runAllTimersAsync();

    // The name is saved on its own right away; the refused list stays on
    // screen with its message but is not sent again.
    expect(save).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenLastCalledWith({ name: "Kontakt", revision: 0 });
    expect(autosave.widget.allowed_origins).toEqual(["https://www.kommun.se/kontakt"]);
    expect(autosave.refusals).toHaveProperty("allowed_origins");
    expect(autosave.status).toBe("refused");
    expect(autosave.hasPending).toBe(false);
    expect(autosave.stranded).toBe(true);

    autosave.patch({ texts: { title: "Hej", welcome: "" } });
    await vi.runAllTimersAsync();
    expect(save).toHaveBeenLastCalledWith({ texts: { title: "Hej", welcome: "" }, revision: 0 });
    expect(autosave.widget.allowed_origins).toEqual(["https://www.kommun.se/kontakt"]);

    // Editing the refused field sends it again and clears its message.
    autosave.patch({ allowed_origins: ["https://www.kommun.se"] });
    expect(autosave.refusals).toEqual({});
    await vi.runAllTimersAsync();
    expect(save).toHaveBeenLastCalledWith({
      allowed_origins: ["https://www.kommun.se"],
      revision: 0
    });
    expect(autosave.status).toBe("saved");
    expect(autosave.stranded).toBe(false);
  });

  it("pins a policy violation to its field and keeps an unrelated edit pending", async () => {
    const save = vi
      .fn()
      .mockRejectedValueOnce(
        refused(400, {
          code: "widget_policy_violation",
          message: "raw",
          violations: ["daily_token_budget_exceeds_policy"]
        })
      )
      .mockImplementation(async (update: Partial<Widget>) => widget(update));
    const autosave = new WidgetAutosave(widget(), save, options(10));

    // A tightened policy refuses even a title edit: the saved budget is the problem.
    autosave.patch({ texts: { title: "Hej", welcome: "" } });
    await vi.runAllTimersAsync();
    expect(save).toHaveBeenCalledTimes(1);
    expect(autosave.status).toBe("error");
    expect(autosave.hasPending).toBe(true);
    expect(Object.keys(autosave.refusals)).toEqual(["limits.daily_token_budget"]);

    autosave.patch({ limits: { daily_token_budget: 900 } as Widget["limits"] });
    expect(autosave.refusals).toEqual({});
    await vi.runAllTimersAsync();
    expect(save).toHaveBeenLastCalledWith({
      texts: { title: "Hej", welcome: "" },
      limits: { daily_token_budget: 900 },
      revision: 0
    });
    expect(autosave.status).toBe("saved");
  });

  it("keeps refused values over a lifecycle response and drops them on reload", async () => {
    const save = vi.fn().mockRejectedValue(
      refused(400, {
        code: "widget_serving_blocked",
        message: "raw",
        blockers: ["allowed_origins_empty"]
      })
    );
    const autosave = new WidgetAutosave(
      widget({ status: "active", allowed_origins: ["https://www.kommun.se"] }),
      save,
      options(10)
    );
    autosave.patch({ allowed_origins: [] });
    await vi.runAllTimersAsync();
    expect(save).toHaveBeenCalledTimes(1);
    expect(autosave.refusals).toHaveProperty("allowed_origins");

    autosave.replace(widget({ status: "paused", allowed_origins: ["https://www.kommun.se"] }));
    expect(autosave.widget.status).toBe("paused");
    expect(autosave.widget.allowed_origins).toEqual([]);

    autosave.reload(widget({ allowed_origins: ["https://www.kommun.se"] }));
    expect(autosave.widget.allowed_origins).toEqual(["https://www.kommun.se"]);
    expect(autosave.refusals).toEqual({});
    expect(autosave.hasRefused).toBe(false);
    expect(autosave.stranded).toBe(false);
  });

  it("makes every flush wait for the save a refusal starts for the rest", async () => {
    let rejectFirst!: (reason: unknown) => void;
    let resolveSecond!: (value: Widget) => void;
    const save = vi
      .fn()
      .mockImplementationOnce(() => new Promise((_, reject) => (rejectFirst = reject)))
      .mockImplementationOnce(() => new Promise((resolve) => (resolveSecond = resolve)));
    const autosave = new WidgetAutosave(widget(), save, options(10));
    autosave.patch({ name: "Kontakt", allowed_origins: ["https://[abc.def]:80"] });

    const owner = autosave.flush();
    let secondDone = false;
    // E.g. linking a template: it must not start while a save is in flight.
    const second = autosave.flush().then(() => (secondDone = true));
    rejectFirst(
      refused(422, [{ loc: ["body", "allowed_origins"], type: "value_error", msg: "Invalid" }])
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(save).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenLastCalledWith({ name: "Kontakt", revision: 0 });
    expect(secondDone).toBe(false);

    resolveSecond(widget({ name: "Kontakt", revision: 1 }));
    await Promise.all([owner, second]);
    expect(secondDone).toBe(true);
    expect(autosave.widget.revision).toBe(1);
  });

  it("drops only the refused groups an action replaces", async () => {
    const save = vi.fn().mockRejectedValue(
      refused(422, [
        { loc: ["body", "texts", "subtitle"], type: "value_error", msg: "Invalid" },
        { loc: ["body", "allowed_origins"], type: "value_error", msg: "Invalid" }
      ])
    );
    const autosave = new WidgetAutosave(widget(), save, options(10));
    autosave.patch({
      texts: { title: "Ny", welcome: "", subtitle: "" },
      allowed_origins: ["https://[abc.def]:80"]
    });
    await vi.runAllTimersAsync();
    expect(Object.keys(autosave.refusals).sort()).toEqual(["allowed_origins", "texts.subtitle"]);

    autosave.discardRefused(["texts", "theme", "language"]);

    expect(autosave.widget.texts).toEqual({ title: "", welcome: "" });
    expect(autosave.widget.allowed_origins).toEqual(["https://[abc.def]:80"]);
    expect(Object.keys(autosave.refusals)).toEqual(["allowed_origins"]);
    expect(autosave.status).toBe("refused");
    expect(autosave.stranded).toBe(true);
  });

  it("counts a draft a field holds back as unsaved until it is released", () => {
    const autosave = new WidgetAutosave(widget(), vi.fn(), { delay: 10 });
    expect(autosave.unsaved).toBe(false);

    autosave.markDraft("allowed_origins", true);
    expect(autosave.unsaved).toBe(true);
    expect(autosave.stranded).toBe(true);

    autosave.markDraft("allowed_origins", false);
    expect(autosave.unsaved).toBe(false);
    expect(autosave.stranded).toBe(false);
  });

  it("a failure that names no field keeps everything pending, as before", async () => {
    const save = vi.fn().mockRejectedValue(refused(503, "down"));
    const autosave = new WidgetAutosave(widget(), save, options(10));
    autosave.patch({ name: "A" });
    await vi.runAllTimersAsync();
    expect(autosave.status).toBe("error");
    expect(autosave.hasPending).toBe(true);
    expect(autosave.hasRefused).toBe(false);
    expect(autosave.stranded).toBe(true);
  });
});

describe("policy autosave", () => {
  const policy = {
    max_daily_token_budget: 1000,
    min_retention_days: 0,
    max_retention_days: 365,
    allow_bot_protection_none: false,
    allow_external_tools: true,
    allow_web_search: true,
    require_access_approval: false
  } as WidgetPolicy;

  it("serialises saves and keeps an edit made while the first save is in flight", async () => {
    let resolveFirst!: (value: WidgetPolicy) => void;
    const save = vi
      .fn<(update: WidgetPolicyUpdate) => Promise<WidgetPolicy>>()
      .mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
      .mockImplementationOnce(async () => ({
        ...policy,
        max_daily_token_budget: 2000,
        min_retention_days: 5
      }));
    const autosave = new Autosave<WidgetPolicy, WidgetPolicyUpdate>(policy, save, { delay: 10 });

    autosave.patch({ max_daily_token_budget: 2000 });
    await vi.advanceTimersByTimeAsync(10);
    expect(save).toHaveBeenCalledTimes(1);
    expect(autosave.status).toBe("saving");

    // Edited while the first response is outstanding: shown at once, sent later.
    autosave.patch({ min_retention_days: 5 });
    expect(autosave.widget.min_retention_days).toBe(5);
    expect(save).toHaveBeenCalledTimes(1);

    // The server echoes the whole policy as of the first patch only.
    resolveFirst({ ...policy, max_daily_token_budget: 2000 });
    await vi.advanceTimersByTimeAsync(0);
    expect(autosave.widget.min_retention_days).toBe(5);

    await vi.runAllTimersAsync();
    expect(save).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenLastCalledWith({ min_retention_days: 5 }, expect.anything());
    expect(autosave.widget).toMatchObject({ max_daily_token_budget: 2000, min_retention_days: 5 });
    expect(autosave.status).toBe("saved");
    expect(autosave.hasPending).toBe(false);
  });
});
