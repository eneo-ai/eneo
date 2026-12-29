import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu, DropdownMenuItem } from "@astryxdesign/core/DropdownMenu";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { useQuery } from "@tanstack/react-query";
import { MoreHorizontal, Trash2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useRef, useState } from "react";
import { QueryStateBoundary } from "@/components/composites/query-state";
import { CARD_HEADING_TINT } from "@/components/composites/settings-rows";
import { useAppContext } from "@/components/providers/app-context";
import { SharePointSetupDemoLauncher } from "./sharepoint-setup-demo";
import { VendorIcon } from "@/features/knowledge/integrations/vendor";
import { browserApi } from "@/lib/api/browser";
import { useFocusRescue } from "@/lib/focus-rescue";
import { cn } from "@/lib/utils";
import { sharepointAppQueryOptions } from "./integrations";
import { SharePointAppConfigDialog } from "./sharepoint-app-config-dialog";
import { SharePointAppDeleteDialog } from "./sharepoint-app-delete-dialog";
import { SharePointAuthBadge, SharePointConnectionHealth } from "./sharepoint-connection-health";

/**
 * SharePoint for the whole organisation: its logo, what it does, whether its
 * Entra ID app is configured and how its sign-in stands, "Konfigurera" or
 * "Uppdatera konfiguration" with the delete in a menu, and once configured
 * the connection's health checklist.
 */
export function SharePointCard() {
  const t = useTranslations();
  const { settings } = useAppContext();
  const headingId = useId();
  const configQuery = useQuery(sharepointAppQueryOptions(browserApi));
  const config = configQuery.data;
  const [showConfig, setShowConfig] = useState(false);
  const [deleteRevision, setDeleteRevision] = useState<string>();
  const mainActionRef = useRef<HTMLButtonElement>(null);
  const rescue = useFocusRescue();

  return (
    <section
      aria-labelledby={headingId}
      data-tour="admin-integrations"
      // `relative` keeps the subscriptions table's visually hidden texts inside
      // the card's clipping, so a 320 px screen does not scroll sideways.
      className="bg-ax-card border-ax-border rounded-ax-container shadow-ax-low relative overflow-hidden border"
    >
      <div
        className={cn(
          "flex flex-wrap items-start gap-x-4 gap-y-3 p-4",
          // Until SharePoint is configured this is all the card holds: tinted, the whole card would be grey.
          config ? CARD_HEADING_TINT : undefined
        )}
      >
        <span className="bg-ax-surface border-ax-border rounded-ax-element shadow-ax-low flex size-14 shrink-0 items-center justify-center border">
          <VendorIcon type="sharepoint" size={36} />
        </span>
        <div className="flex min-w-0 flex-[1_1_16rem] flex-col gap-1">
          <Heading level={2} id={headingId} className="text-lg break-words">
            {t("integration_vendor_sharepoint")}
          </Heading>
          <Text type="supporting">{t("sharepoint_integration_description")}</Text>
          <div className="mt-2">
            <QueryStateBoundary
              query={configQuery}
              rows={1}
              loadingLabel={t("loading_configuration")}
              errorTitle={t("sharepoint_app_load_failed")}
            >
              {(saved) =>
                saved ? (
                  <div className="flex flex-wrap gap-2">
                    {/* Neutral: the sign-in badge beside it carries the health. */}
                    <Badge variant="neutral" label={t("integration_status_configured")} />
                    <SharePointAuthBadge config={saved} />
                  </div>
                ) : (
                  <div className="flex flex-col items-start gap-2">
                    <Badge variant="neutral" label={t("integration_status_not_configured")} />
                    <Text type="supporting">
                      {t("admin_integrations_sharepoint_not_configured")}
                    </Text>
                  </div>
                )
              }
            </QueryStateBoundary>
          </div>
        </div>
        {settings.sharepoint_fixture_mode_available && <SharePointSetupDemoLauncher />}
        {/* Only once the config is known: a failed first read is not "not configured". */}
        {config !== undefined ? (
          <div className="flex items-center gap-1">
            <Button
              ref={mainActionRef}
              label={config ? t("update_configuration") : t("configure_sharepoint_app")}
              variant={config ? "secondary" : "primary"}
              onClick={() => setShowConfig(true)}
            />
            {config ? (
              <DropdownMenu
                button={{
                  label: t("admin_integrations_sharepoint_menu"),
                  tooltip: t("admin_integrations_sharepoint_menu"),
                  icon: <MoreHorizontal className="size-4" aria-hidden="true" />,
                  isIconOnly: true,
                  variant: "ghost"
                }}
                hasChevron={false}
                alignment="end"
              >
                <DropdownMenuItem
                  icon={Trash2}
                  label={t("delete_sharepoint_app")}
                  variant="destructive"
                  onClick={() => setDeleteRevision(config.configuration_revision)}
                />
              </DropdownMenu>
            ) : null}
          </div>
        ) : null}
      </div>

      {config ? (
        <div className="border-ax-border border-t">
          <SharePointConnectionHealth config={config} onEdit={() => setShowConfig(true)} />
        </div>
      ) : null}

      <SharePointAppConfigDialog
        open={showConfig}
        onOpenChange={setShowConfig}
        onRequestDelete={(revision) => {
          setShowConfig(false);
          setDeleteRevision(revision);
        }}
      />
      <SharePointAppDeleteDialog
        open={deleteRevision !== undefined}
        revision={deleteRevision}
        onOpenChange={(open) => {
          if (!open) setDeleteRevision(undefined);
        }}
        // The menu that opened the dialog goes with the config; "Konfigurera" takes its place.
        onDeleted={() => rescue(() => mainActionRef.current)}
      />
    </section>
  );
}
