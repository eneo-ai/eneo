import { describe, expect, test } from "vitest";
import { m } from "$lib/paraglide/messages";
import {
  initialFormValues,
  localInputToIso,
  targetLabel,
  toLocalInputValue,
  validateOperationalMessageForm,
  type OperationalMessageAdmin,
  type OperationalMessageFormValues
} from "./operationalMessageForm";

function values(overrides: Partial<OperationalMessageFormValues> = {}) {
  return {
    message: "Planned maintenance",
    severity: "info",
    startsAt: "2026-11-18T10:00",
    endsAt: "2026-11-18T12:00",
    noEnd: false,
    scopeType: "organisation",
    scopeId: "",
    showInPublic: false,
    ...overrides
  } satisfies OperationalMessageFormValues;
}

describe("operational message times", () => {
  test("a local input value round-trips through a timezone-aware ISO string", () => {
    const iso = localInputToIso("2026-11-18T10:30");
    expect(iso).toMatch(/Z$/);
    expect(toLocalInputValue(iso!)).toBe("2026-11-18T10:30");
  });

  test("an empty or invalid value has no moment", () => {
    expect(localInputToIso("")).toBeNull();
    expect(localInputToIso("not a date")).toBeNull();
  });
});

describe("initial form values", () => {
  test("a new message starts now, as info, with an end to choose", () => {
    const now = new Date(2026, 10, 18, 9, 5, 42);
    expect(initialFormValues(null, now)).toEqual({
      message: "",
      severity: "info",
      startsAt: "2026-11-18T09:05",
      endsAt: "",
      noEnd: false,
      scopeType: "organisation",
      scopeId: "",
      showInPublic: false
    });
  });

  test("a new message for an assistant shows in public assistants by default", () => {
    expect(initialFormValues(null, new Date(), { scopeType: "assistant" })).toMatchObject({
      scopeType: "assistant",
      showInPublic: true
    });
    expect(
      initialFormValues(null, new Date(), { scopeType: "space", scopeId: "space-1" })
    ).toMatchObject({ scopeType: "space", scopeId: "space-1", showInPublic: false });
  });

  test("a message without an end opens with No end on", () => {
    const existing: OperationalMessageAdmin = {
      id: "message-1",
      message: "Upgrade",
      severity: "warning",
      starts_at: new Date(2026, 10, 18, 10, 0).toISOString(),
      ends_at: null,
      status: "active",
      scope_type: "model",
      scope_id: "model-1",
      scope_name: "Llama",
      space_id: null,
      show_in_public: true,
      created_by: "admin@example.com",
      created_at: "2026-11-17T10:00:00Z",
      updated_at: "2026-11-17T10:00:00Z"
    };
    expect(initialFormValues(existing)).toMatchObject({
      severity: "warning",
      startsAt: "2026-11-18T10:00",
      endsAt: "",
      noEnd: true,
      scopeType: "model",
      scopeId: "model-1",
      showInPublic: true
    });
  });
});

describe("validateOperationalMessageForm", () => {
  test("builds a trimmed request with timezone-aware times", () => {
    const { errors, payload } = validateOperationalMessageForm(
      values({ message: "  Planned maintenance  ", severity: "warning" })
    );
    expect(errors).toEqual({});
    expect(payload).toEqual({
      message: "Planned maintenance",
      severity: "warning",
      starts_at: new Date(2026, 10, 18, 10, 0).toISOString(),
      ends_at: new Date(2026, 10, 18, 12, 0).toISOString(),
      scope_type: "organisation",
      scope_id: null,
      show_in_public: false
    });
  });

  test("a model or assistant target needs one chosen", () => {
    expect(validateOperationalMessageForm(values({ scopeType: "model" })).errors).toEqual({
      scopeId: m.operational_messages_error_model_required()
    });
    expect(validateOperationalMessageForm(values({ scopeType: "assistant" })).errors).toEqual({
      scopeId: m.operational_messages_error_assistant_required()
    });
    const { payload } = validateOperationalMessageForm(
      values({ scopeType: "assistant", scopeId: "assistant-1", showInPublic: true })
    );
    expect(payload).toMatchObject({
      scope_type: "assistant",
      scope_id: "assistant-1",
      show_in_public: true
    });
  });

  test("names the target for the lists", () => {
    expect(targetLabel({ scope_type: "organisation", scope_name: null })).toBe(
      m.operational_messages_target_organisation()
    );
    expect(targetLabel({ scope_type: "space", scope_name: "Bygglov" })).toBe(
      m.operational_messages_target_space({ name: "Bygglov" })
    );
  });

  test("requires a message that is not blank", () => {
    const { errors, payload } = validateOperationalMessageForm(values({ message: "   " }));
    expect(payload).toBeNull();
    expect(errors.message).toBe(m.operational_messages_error_message_required());
  });

  test("requires a start", () => {
    const { errors } = validateOperationalMessageForm(values({ startsAt: "" }));
    expect(errors.startsAt).toBe(m.operational_messages_error_start_required());
  });

  test("requires an end unless No end is on", () => {
    expect(validateOperationalMessageForm(values({ endsAt: "" })).errors.endsAt).toBe(
      m.operational_messages_error_end_required()
    );

    const { errors, payload } = validateOperationalMessageForm(
      values({ endsAt: "2026-11-18T08:00", noEnd: true })
    );
    expect(errors).toEqual({});
    expect(payload?.ends_at).toBeNull();
  });

  test.each(["2026-11-18T10:00", "2026-11-18T09:59"])(
    "rejects an end at %s, not after the start",
    (endsAt) => {
      const { errors, payload } = validateOperationalMessageForm(values({ endsAt }));
      expect(payload).toBeNull();
      expect(errors.endsAt).toBe(m.operational_messages_error_end_before_start());
    }
  );
});
