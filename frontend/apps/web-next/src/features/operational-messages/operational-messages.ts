import { queryOptions } from "@tanstack/react-query";
import type { EneoClient } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";

/** A message as the administration page lists it, with its status. */
export type OperationalMessage = Schema<"OperationalMessageAdmin">;
/** A message as every user's banner shows it. */
export type OperationalMessageBanner = Schema<"OperationalMessageBanner">;
export type OperationalMessageSeverity = Schema<"OperationalMessageSeverity">;
export type OperationalMessageStatus = Schema<"OperationalMessageStatus">;
export type OperationalMessageWrite = Schema<"OperationalMessageWrite">;
export type OperationalMessageScope = Schema<"OperationalMessageScope">;

/** A message for everyone in the organisation, as opposed to a targeted one. */
export function isOrganisationWide(message: Pick<OperationalMessage, "scope_type">): boolean {
  return message.scope_type === "organisation";
}

/** Targets that are set in a space and can only be changed there. */
export function isSpaceTarget(scope: OperationalMessageScope): boolean {
  return scope === "space" || scope === "assistant";
}

type Translate = (key: string, values?: Record<string, string>) => string;

/**
 * Who sees a message, in words: "Yta: Socialtjänsten". A target whose name is
 * gone (deleted) says only what kind it is.
 */
export function targetLabel(
  t: Translate,
  message: Pick<OperationalMessage, "scope_type" | "scope_name">
): string {
  const name = message.scope_name;
  switch (message.scope_type) {
    case "organisation":
      return t("operational_messages_target_organisation");
    case "space":
      return name
        ? t("operational_messages_target_space", { name })
        : t("operational_messages_space_label");
    case "assistant":
      return name
        ? t("operational_messages_target_assistant", { name })
        : t("operational_messages_assistant_label");
    case "model":
      return name
        ? t("operational_messages_target_model", { name })
        : t("operational_messages_model_label");
  }
}

/** The backend's limit on a message's length. */
export const MESSAGE_MAX_LENGTH = 1000;

/**
 * Prefix of both operational message queries, so a change made on the
 * administration page refreshes the list and the banner together.
 */
export const OPERATIONAL_MESSAGES_KEY = ["operational-messages"];

/**
 * How often the banner asks again, so a message that starts or ends shows or
 * goes without a reload. React Query pauses it in a hidden tab, and a tab
 * that comes back refetches at once.
 */
export const ACTIVE_MESSAGES_REFRESH_MS = 2 * 60_000;

export function operationalMessagesQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: [...OPERATIONAL_MESSAGES_KEY, "admin"],
    queryFn: async (): Promise<OperationalMessage[]> => {
      const page = await unwrap(api.GET("/api/v1/admin/operational-messages/"));
      return page.items;
    }
  });
}

/** A space's own messages, for its administrators. */
export function spaceOperationalMessagesQueryOptions(api: EneoClient, spaceId: string) {
  return queryOptions({
    queryKey: [...OPERATIONAL_MESSAGES_KEY, "space", spaceId],
    queryFn: async (): Promise<OperationalMessage[]> => {
      const page = await unwrap(
        api.GET("/api/v1/spaces/{space_id}/operational-messages/", {
          params: { path: { space_id: spaceId } }
        })
      );
      return page.items;
    }
  });
}

/**
 * The messages for one assistant, its space or its model that show now; never
 * the organisation's, which the shell's banner shows.
 */
export function assistantOperationalMessagesQueryOptions(api: EneoClient, assistantId: string) {
  return queryOptions({
    queryKey: [...OPERATIONAL_MESSAGES_KEY, "active", "assistant", assistantId],
    queryFn: async (): Promise<OperationalMessageBanner[]> => {
      const page = await unwrap(
        api.GET("/api/v1/operational-messages/active/", {
          params: { query: { assistant_id: assistantId } }
        })
      );
      return page.items;
    },
    refetchInterval: ACTIVE_MESSAGES_REFRESH_MS
  });
}

export function activeOperationalMessagesQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: [...OPERATIONAL_MESSAGES_KEY, "active"],
    queryFn: async (): Promise<OperationalMessageBanner[]> => {
      const page = await unwrap(api.GET("/api/v1/operational-messages/active/"));
      return page.items;
    },
    refetchInterval: ACTIVE_MESSAGES_REFRESH_MS
  });
}

const pad = (value: number) => String(value).padStart(2, "0");

/**
 * An instant as the wall-clock value of a date-time field in the browser's
 * time zone ("2026-11-18T09:30"), or undefined for a missing or invalid one.
 */
export function toLocalDateTime(value: string | Date | null | undefined): string | undefined {
  if (!value) return undefined;
  const date = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(date.getTime())) return undefined;
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/**
 * A date-time field's wall-clock value, read in the browser's time zone, as a
 * timezone-aware ISO instant for the API; null when it is empty or invalid.
 * A date-time without an offset parses as local time (ECMAScript).
 */
export function fromLocalDateTime(value: string | undefined): string | null {
  if (!value || !value.includes("T")) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

export type MessageDraft = {
  message: string;
  severity: OperationalMessageSeverity;
  /** The start field's wall-clock value. */
  start: string | undefined;
  /** The end field's wall-clock value; ignored while `noEnd` is on. */
  end: string | undefined;
  noEnd: boolean;
  /** Who sees the message. */
  scopeType: OperationalMessageScope;
  /** The space, assistant or model targeted; ignored for the organisation. */
  scopeId: string | undefined;
  showInPublic: boolean;
};

export type MessageProblem =
  | "message_required"
  | "message_too_long"
  | "start_required"
  | "end_required"
  | "end_before_start"
  | "model_required"
  | "assistant_required";

export type MessageProblems = {
  message?: MessageProblem;
  target?: MessageProblem;
  start?: MessageProblem;
  end?: MessageProblem;
};

/** What stops a draft from being saved, per field, as the backend would refuse it. */
export function messageProblems(draft: MessageDraft): MessageProblems {
  const problems: MessageProblems = {};
  const text = draft.message.trim();
  if (!text) problems.message = "message_required";
  else if (text.length > MESSAGE_MAX_LENGTH) problems.message = "message_too_long";
  if (!draft.scopeId) {
    if (draft.scopeType === "model") problems.target = "model_required";
    else if (draft.scopeType === "assistant") problems.target = "assistant_required";
  }
  const start = fromLocalDateTime(draft.start);
  if (!start) problems.start = "start_required";
  if (!draft.noEnd) {
    const end = fromLocalDateTime(draft.end);
    if (!end) problems.end = "end_required";
    else if (start && Date.parse(end) <= Date.parse(start)) problems.end = "end_before_start";
  }
  return problems;
}

/** The request body for a draft without problems. */
export function messageBody(draft: MessageDraft): OperationalMessageWrite {
  return {
    message: draft.message.trim(),
    severity: draft.severity,
    starts_at: fromLocalDateTime(draft.start) ?? "",
    ends_at: draft.noEnd ? null : fromLocalDateTime(draft.end),
    scope_type: draft.scopeType,
    scope_id: draft.scopeType === "organisation" ? null : (draft.scopeId ?? null),
    show_in_public: draft.showInPublic
  };
}

/** Where a new message points before anyone changes it. */
export type DraftTarget = { scopeType: OperationalMessageScope; scopeId?: string };

/**
 * A new message shows in public assistants by default only when it targets
 * an assistant: an outage there is what a public visitor meets.
 */
export function publicByDefault(scopeType: OperationalMessageScope): boolean {
  return scopeType === "assistant";
}

/**
 * The form's starting values: a message being edited (its target and public
 * choice as stored), or a new one that starts now at `target`.
 */
export function initialDraft(
  message: OperationalMessage | null,
  now = new Date(),
  target: DraftTarget = { scopeType: "organisation" }
): MessageDraft {
  if (!message) {
    return {
      message: "",
      severity: "info",
      start: toLocalDateTime(now),
      end: undefined,
      noEnd: false,
      scopeType: target.scopeType,
      scopeId: target.scopeId,
      showInPublic: publicByDefault(target.scopeType)
    };
  }
  return {
    message: message.message,
    severity: message.severity,
    start: toLocalDateTime(message.starts_at),
    end: toLocalDateTime(message.ends_at),
    noEnd: message.ends_at === null,
    scopeType: message.scope_type,
    scopeId: message.scope_id ?? undefined,
    showInPublic: message.show_in_public
  };
}
