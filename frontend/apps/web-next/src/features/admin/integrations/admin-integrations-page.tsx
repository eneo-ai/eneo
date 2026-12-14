import { Heading } from "@astryxdesign/core/Heading";
import { useSuspenseQuery } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { useId } from "react";
import { PageHeader } from "@/components/composites/page-header";
import { browserApi } from "@/lib/api/browser";
import { tenantIntegrationsQueryOptions } from "./integrations";
import { useAppContext } from "@/components/providers/app-context";
import { SharePointSetupDemoLauncher } from "./sharepoint-setup-demo";
import { SharePointCard } from "./sharepoint-card";

/** Who connects what: personal accounts in personal spaces, the organisation's app in shared ones. */
function HowIntegrationsWork() {
  const t = useTranslations();
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-2">
      <Heading level={2} id={headingId} className="text-base">
        {t("how_integrations_work")}
      </Heading>
      <ul className="text-ax-text-secondary flex list-disc flex-col gap-1 ps-5 text-sm">
        <li>{t("personal_spaces_description")}</li>
        <li>{t("shared_spaces_description")}</li>
        <li>{t("no_person_dependency_description")}</li>
      </ul>
    </section>
  );
}

/**
 * Tenant knowledge providers, as production has them: SharePoint's app
 * configuration and connection health, and how personal and shared spaces
 * use it. Providers are not linked or unlinked here: removing the tenant
 * link cascades to every user's connection and all imported knowledge.
 */
export function AdminIntegrationsPage() {
  const t = useTranslations();
  const { settings } = useAppContext();
  // SharePoint only, as production: the other providers are not ready to enable.
  const { data: hasSharePoint } = useSuspenseQuery({
    ...tenantIntegrationsQueryOptions(browserApi),
    select: (items) => items.some((integration) => integration.integration_type === "sharepoint")
  });

  return (
    <div className="flex w-full max-w-4xl flex-col gap-8">
      <PageHeader title={t("integrations")} description={t("admin_integrations_grid_hint")} />
      {hasSharePoint ? (
        <SharePointCard />
      ) : settings.sharepoint_fixture_mode_available ? (
        <div>
          <SharePointSetupDemoLauncher />
        </div>
      ) : null}
      <HowIntegrationsWork />
    </div>
  );
}
