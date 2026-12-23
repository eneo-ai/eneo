import { queryOptions, useQueryClient } from "@tanstack/react-query";
import type { EneoClient } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import { useTranslations } from "use-intl";
import { toast } from "@/lib/toast";
import type { Schema } from "@/lib/api/models";

type TenantIntegration = Schema<"TenantIntegration">;
export type SharePointApp = Schema<"TenantSharePointAppPublic">;
export type SharePointSubscription = Schema<"SharePointSubscriptionPublic">;

export const TENANT_INTEGRATIONS_KEY = ["admin-tenant-integrations"];
export const SHAREPOINT_APP_KEY = ["admin-sharepoint-app"];
export const SHAREPOINT_SUBSCRIPTIONS_KEY = ["admin-sharepoint-subscriptions"];

/** sessionStorage key for a service-account sign-in in flight; the callback page checks it. */
export const SHAREPOINT_OAUTH_STATE_KEY = "sharepoint_service_account_oauth";

/** A stale edit or confirmation must never be resubmitted against fresh data. */
export function useSharePointConflict() {
  const t = useTranslations();
  const client = useQueryClient();
  return (error: unknown) => {
    if (!(error instanceof EneoApiError) || (error.status !== 409 && error.status !== 428))
      return false;
    toast.error(t("sharepoint_configuration_changed"));
    void client.invalidateQueries({ queryKey: SHAREPOINT_APP_KEY });
    void client.invalidateQueries({ queryKey: SHAREPOINT_SUBSCRIPTIONS_KEY });
    return true;
  };
}

export function tenantIntegrationsQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: TENANT_INTEGRATIONS_KEY,
    queryFn: async (): Promise<TenantIntegration[]> => {
      const page = await unwrap(api.GET("/api/v1/integrations/tenant/"));
      return page.items;
    }
  });
}

/** The tenant's SharePoint Azure-AD app config (null when not configured). */
export function sharepointAppQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: SHAREPOINT_APP_KEY,
    queryFn: (): Promise<SharePointApp | null> => unwrap(api.GET("/api/v1/admin/sharepoint/app"))
  });
}

/** Webhook subscriptions for the tenant (with renewal-health fields). */
export function sharepointSubscriptionsQueryOptions(api: EneoClient) {
  return queryOptions({
    queryKey: SHAREPOINT_SUBSCRIPTIONS_KEY,
    queryFn: async (): Promise<SharePointSubscription[]> => {
      const result = await unwrap(api.GET("/api/v1/admin/sharepoint/subscriptions"));
      return Array.isArray(result) ? result : [];
    }
  });
}
