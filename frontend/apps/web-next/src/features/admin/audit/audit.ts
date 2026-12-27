import { queryOptions } from "@tanstack/react-query";
import type { EneoClient } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import type { Schema } from "@/lib/api/models";
import { dayEnd, dayStart, type IsoDate } from "@/lib/calendar-date";

export type AuditLog = Schema<"AuditLogResponse">;
export type ActionType = Schema<"ActionType">;
export type CategoryType = Schema<"CategoryType">;
export type ActionConfig = Schema<"ActionConfig">;
export type CategoryConfig = Schema<"CategoryConfig">;
export type RetentionPolicy = Schema<"RetentionPolicyResponse">;
export type ExportJobStatus = Schema<"ExportJobStatusResponse">;
export type ExportJobRequest = Schema<"ExportJobRequest">;
export type AuditExportFormat = NonNullable<ExportJobRequest["format"]>;

export const AUDIT_PAGE_SIZE = 100;
/** The server refuses a shorter or longer search in the log. */
export const MIN_LOG_SEARCH_LENGTH = 3;
export const MAX_LOG_SEARCH_LENGTH = 100;
export const AUDIT_LOGS_KEY = ["audit-logs"];
export const AUDIT_CONFIG_KEY = ["audit-config"];
export const AUDIT_ACTION_CONFIG_KEY = ["audit-action-config"];

export type AuditFilters = {
  page: number;
  /** The period as whole days where the administrator is, both included. */
  from_date?: IsoDate;
  to_date?: IsoDate;
  actions: ActionType[];
  search: string;
  /** Actor filter, combined with the other ordinary log filters. */
  userId?: string;
  /** Display label (email) for the selected user, for the active-filter chip. */
  userLabel?: string;
};

/** Display label for an action / category — keys come from the converted catalogs. */
export function actionLabel(t: (key: string) => string, action: ActionType): string {
  return t(`audit_action_${action}`);
}
export function categoryLabel(t: (key: string) => string, category: CategoryType): string {
  return t(`audit_category_${category}`);
}

export function auditSearchTooShort(value: string) {
  // Count Unicode code points like the API, including for non-BMP characters.
  const length = Array.from(value.trim()).length;
  return length > 0 && length < MIN_LOG_SEARCH_LENGTH;
}

/** The filters as the server takes them, the same for the list and its export. */
function serverFilters(filters: AuditFilters) {
  const search = filters.search.trim();
  return {
    from_date: filters.from_date && dayStart(filters.from_date),
    to_date: filters.to_date && dayEnd(filters.to_date),
    actor_id: filters.userId || undefined,
    actions: filters.actions.length > 0 ? filters.actions : undefined,
    search: auditSearchTooShort(search) ? undefined : search || undefined
  };
}

export function auditLogsQueryOptions(api: EneoClient, filters: AuditFilters) {
  const query = {
    page: filters.page,
    page_size: AUDIT_PAGE_SIZE,
    ...serverFilters(filters)
  };
  return queryOptions({
    queryKey: [...AUDIT_LOGS_KEY, query],
    retry: false, // a 401 here means "needs an access session", not a transient error
    queryFn: () => unwrap(api.GET("/api/v1/audit/logs", { params: { query } }))
  });
}

export function auditExportRequest(
  filters: AuditFilters,
  format: AuditExportFormat
): ExportJobRequest | null {
  // Dropping a visible search would silently broaden the export.
  if (auditSearchTooShort(filters.search)) return null;
  return { ...serverFilters(filters), format };
}

export function retentionPolicyQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: ["audit-retention"],
    queryFn: () => unwrap(api.GET("/api/v1/audit/retention-policy"))
  });
}

/** All action types grouped by category, for the filter's multi-select. */
export function auditActionConfigQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: AUDIT_ACTION_CONFIG_KEY,
    queryFn: async (): Promise<ActionConfig[]> => {
      const response = await unwrap(api.GET("/api/v1/audit/config/actions"));
      return response.actions;
    }
  });
}

export function auditConfigQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: AUDIT_CONFIG_KEY,
    queryFn: async (): Promise<CategoryConfig[]> => {
      const response = await unwrap(api.GET("/api/v1/audit/config"));
      return response.categories;
    }
  });
}
