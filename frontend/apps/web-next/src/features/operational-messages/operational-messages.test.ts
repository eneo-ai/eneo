import { describe, expect, it } from "vitest";
import {
  fromLocalDateTime,
  initialDraft,
  messageBody,
  messageProblems,
  toLocalDateTime,
  type MessageDraft
} from "./operational-messages";

// Tests run in Asia/Kolkata (UTC+05:30, src/test/time-zone.test.ts).
const draft = (patch: Partial<MessageDraft> = {}): MessageDraft => ({
  message: "Planerat underhåll i kväll.",
  severity: "info",
  start: "2026-11-18T09:30",
  end: "2026-11-18T12:00",
  noEnd: false,
  scopeType: "organisation",
  scopeId: undefined,
  showInPublic: false,
  ...patch
});

describe("date-time field values", () => {
  it("reads a field's wall clock in the browser's time zone and sends it as an instant", () => {
    expect(fromLocalDateTime("2026-11-18T09:30")).toBe("2026-11-18T04:00:00.000Z");
    expect(fromLocalDateTime(undefined)).toBeNull();
    expect(fromLocalDateTime("2026-11-18")).toBeNull();
  });

  it("shows an instant as the browser's wall clock", () => {
    expect(toLocalDateTime("2026-11-18T04:00:00Z")).toBe("2026-11-18T09:30");
    expect(toLocalDateTime(null)).toBeUndefined();
    expect(toLocalDateTime("not a date")).toBeUndefined();
  });
});

describe("messageProblems", () => {
  it("accepts a complete message", () => {
    expect(messageProblems(draft())).toEqual({});
  });

  it("requires a message that is not only spaces, and at most 1000 characters", () => {
    expect(messageProblems(draft({ message: "   " })).message).toBe("message_required");
    expect(messageProblems(draft({ message: "a".repeat(1001) })).message).toBe("message_too_long");
    expect(messageProblems(draft({ message: ` ${"a".repeat(1000)} ` })).message).toBeUndefined();
  });

  it("requires the model or assistant a message targets", () => {
    expect(messageProblems(draft({ scopeType: "model" })).target).toBe("model_required");
    expect(messageProblems(draft({ scopeType: "assistant" })).target).toBe("assistant_required");
    expect(messageProblems(draft({ scopeType: "assistant", scopeId: "a-1" }))).toEqual({});
  });

  it("requires a start", () => {
    expect(messageProblems(draft({ start: undefined })).start).toBe("start_required");
  });

  it("requires an end after the start unless there is no end", () => {
    expect(messageProblems(draft({ end: undefined })).end).toBe("end_required");
    expect(messageProblems(draft({ end: "2026-11-18T09:30" })).end).toBe("end_before_start");
    expect(messageProblems(draft({ end: "2026-11-17T12:00" })).end).toBe("end_before_start");
    expect(messageProblems(draft({ end: undefined, noEnd: true }))).toEqual({});
    expect(messageProblems(draft({ end: "2026-11-17T12:00", noEnd: true }))).toEqual({});
  });
});

describe("messageBody", () => {
  it("trims the message and sends aware instants", () => {
    expect(messageBody(draft({ message: "  Underhåll  ", severity: "warning" }))).toEqual({
      message: "Underhåll",
      severity: "warning",
      starts_at: "2026-11-18T04:00:00.000Z",
      ends_at: "2026-11-18T06:30:00.000Z",
      scope_type: "organisation",
      scope_id: null,
      show_in_public: false
    });
  });

  it("sends the target, and no id for the organisation", () => {
    expect(messageBody(draft({ scopeType: "organisation", scopeId: "stale" })).scope_id).toBeNull();
    expect(messageBody(draft({ scopeType: "model", scopeId: "model-1" }))).toMatchObject({
      scope_type: "model",
      scope_id: "model-1"
    });
  });

  it("sends no end while No end is on", () => {
    expect(messageBody(draft({ noEnd: true })).ends_at).toBeNull();
  });
});

describe("initialDraft", () => {
  it("starts a new message now, with an end to choose", () => {
    expect(initialDraft(null, new Date("2026-11-18T04:00:00Z"))).toEqual({
      message: "",
      severity: "info",
      start: "2026-11-18T09:30",
      end: undefined,
      noEnd: false,
      scopeType: "organisation",
      scopeId: undefined,
      showInPublic: false
    });
  });

  it("shows a new message in public assistants by default only when it targets an assistant", () => {
    const now = new Date("2026-11-18T04:00:00Z");
    expect(initialDraft(null, now, { scopeType: "assistant" }).showInPublic).toBe(true);
    expect(initialDraft(null, now, { scopeType: "space", scopeId: "s-1" })).toMatchObject({
      scopeType: "space",
      scopeId: "s-1",
      showInPublic: false
    });
  });

  it("opens a message without an end with No end on", () => {
    const message = {
      id: "m-1",
      message: "Störning",
      severity: "warning" as const,
      starts_at: "2026-11-18T04:00:00Z",
      ends_at: null,
      status: "active" as const,
      created_at: "2026-11-18T04:00:00Z",
      updated_at: "2026-11-18T04:00:00Z",
      scope_type: "model" as const,
      scope_id: "model-1",
      scope_name: "GPT-5",
      space_id: null,
      show_in_public: false,
      created_by: null
    };
    expect(initialDraft(message)).toMatchObject({
      severity: "warning",
      start: "2026-11-18T09:30",
      end: undefined,
      noEnd: true,
      scopeType: "model",
      scopeId: "model-1",
      showInPublic: false
    });
  });
});
