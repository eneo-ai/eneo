/*
    Copyright (c) 2026 Sundsvalls Kommun
*/

import type { components } from "@eneo/eneo-js";
import { intlLocale } from "$lib/core/formatting/dateTime";
import { m } from "$lib/paraglide/messages";

export type OperationalMessageAdmin = components["schemas"]["OperationalMessageAdmin"];
export type OperationalMessageBanner = components["schemas"]["OperationalMessageBanner"];
export type OperationalMessageWrite = components["schemas"]["OperationalMessageWrite"];
export type OperationalMessageSeverity = components["schemas"]["OperationalMessageSeverity"];
export type OperationalMessageStatus = components["schemas"]["OperationalMessageStatus"];
export type OperationalMessageScope = components["schemas"]["OperationalMessageScope"];

/** A space, assistant or model a message can target. */
export type TargetOption = { id: string; name: string };

/**
 * The targets the form offers. An organisation admin targets the organisation or a model;
 * a space admin targets the space or one of its assistants.
 */
export type MessageTargets =
  | { kind: "admin"; models: TargetOption[] }
  | { kind: "space"; spaceId: string; assistants: TargetOption[] };

export const MESSAGE_MAX_LENGTH = 1000;

/** What the form holds: times as `datetime-local` values in the browser's time zone. */
export type OperationalMessageFormValues = {
  message: string;
  severity: OperationalMessageSeverity;
  startsAt: string;
  endsAt: string;
  noEnd: boolean;
  scopeType: OperationalMessageScope;
  /** The targeted space, assistant or model; empty for the organisation. */
  scopeId: string;
  showInPublic: boolean;
};

export type OperationalMessageFormErrors = Partial<
  Record<"message" | "startsAt" | "endsAt" | "scopeId", string>
>;

/** A message for one assistant shows in its public widget by default; others do not. */
export function defaultShowInPublic(scopeType: OperationalMessageScope): boolean {
  return scopeType === "assistant";
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/** A `datetime-local` value (`YYYY-MM-DDTHH:mm`) for a moment, in the browser's time zone. */
export function toLocalInputValue(value: Date | string): string {
  const date = new Date(value);
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/**
 * The moment a `datetime-local` value names in the browser's time zone, as an ISO
 * string in UTC (`…Z`), which the API reads as timezone-aware. Null when empty or invalid.
 */
export function localInputToIso(value: string): string | null {
  if (!value) return null;
  // A date-time string without an offset is local time (ECMAScript Date Time String Format).
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

/**
 * Starting values: the message being edited, or a new info message starting now with an end
 * to fill in, for the given target.
 */
export function initialFormValues(
  initial?: OperationalMessageAdmin | null,
  now: Date = new Date(),
  target: { scopeType: OperationalMessageScope; scopeId?: string } = {
    scopeType: "organisation"
  }
): OperationalMessageFormValues {
  if (initial) {
    return {
      message: initial.message,
      severity: initial.severity,
      startsAt: toLocalInputValue(initial.starts_at),
      endsAt: initial.ends_at ? toLocalInputValue(initial.ends_at) : "",
      noEnd: initial.ends_at === null,
      scopeType: initial.scope_type,
      scopeId: initial.scope_id ?? "",
      showInPublic: initial.show_in_public
    };
  }
  return {
    message: "",
    severity: "info",
    startsAt: toLocalInputValue(now),
    endsAt: "",
    noEnd: false,
    scopeType: target.scopeType,
    scopeId: target.scopeId ?? "",
    showInPublic: defaultShowInPublic(target.scopeType)
  };
}

/** Checks the form as the API would, and builds the request body when it passes. */
export function validateOperationalMessageForm(values: OperationalMessageFormValues): {
  errors: OperationalMessageFormErrors;
  payload: OperationalMessageWrite | null;
} {
  const errors: OperationalMessageFormErrors = {};
  const message = values.message.trim();
  if (!message) errors.message = m.operational_messages_error_message_required();

  const startsAt = localInputToIso(values.startsAt);
  if (!startsAt) errors.startsAt = m.operational_messages_error_start_required();

  let endsAt: string | null = null;
  if (!values.noEnd) {
    endsAt = localInputToIso(values.endsAt);
    if (!endsAt) {
      errors.endsAt = m.operational_messages_error_end_required();
    } else if (startsAt && new Date(endsAt) <= new Date(startsAt)) {
      errors.endsAt = m.operational_messages_error_end_before_start();
    }
  }

  const organisation = values.scopeType === "organisation";
  if (!organisation && !values.scopeId) {
    errors.scopeId =
      values.scopeType === "assistant"
        ? m.operational_messages_error_assistant_required()
        : m.operational_messages_error_model_required();
  }

  if (Object.keys(errors).length > 0 || !startsAt) return { errors, payload: null };
  return {
    errors,
    payload: {
      message,
      severity: values.severity,
      starts_at: startsAt,
      ends_at: endsAt,
      scope_type: values.scopeType,
      scope_id: organisation ? null : values.scopeId,
      show_in_public: values.showInPublic
    }
  };
}

/** A moment for display, in the user's language and time zone, e.g. "Nov 18, 2026, 10:00 AM". */
export function formatMessageTime(value: string): string {
  return new Intl.DateTimeFormat(intlLocale(), { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(value)
  );
}

export function severityLabel(severity: OperationalMessageSeverity): string {
  return severity === "warning"
    ? m.operational_messages_severity_warning()
    : m.operational_messages_severity_info();
}

export function statusLabel(status: OperationalMessageStatus): string {
  switch (status) {
    case "scheduled":
      return m.operational_messages_status_scheduled();
    case "active":
      return m.operational_messages_status_active();
    case "ended":
      return m.operational_messages_status_ended();
  }
}

/** Where a message shows, for the lists: "Whole organisation", "Space: Building permits" … */
export function targetLabel(
  item: Pick<OperationalMessageAdmin, "scope_type" | "scope_name">
): string {
  const name = item.scope_name ?? "–";
  switch (item.scope_type) {
    case "organisation":
      return m.operational_messages_target_organisation();
    case "space":
      return m.operational_messages_target_space({ name });
    case "assistant":
      return m.operational_messages_target_assistant({ name });
    case "model":
      return m.operational_messages_target_model({ name });
  }
}
