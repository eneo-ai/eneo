import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { Button as AstryxButton } from "@astryxdesign/core/Button";
import { useQuery } from "@tanstack/react-query";
import Link from "@/lib/link";
import { useTranslations } from "use-intl";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog";
import { browserApi } from "@/lib/api/browser";
import { QueryStateBoundary } from "@/components/composites/query-state";
import { useAppContext } from "@/components/providers/app-context";
import { useSpace } from "@/features/spaces/use-space";
import { availableIntegrationsQueryOptions, type UserIntegration } from "../queries";
import { integrationSetupAction } from "../setup-action";
import { SharePointImportDialog } from "./sharepoint-import";

/**
 * Knowledge-import integrations for this space. Matches the Svelte knowledge
 * layout: SharePoint only (Confluence import is disabled there too), and
 * personal spaces offer user-OAuth integrations while shared/org spaces offer
 * admin-configured tenant apps.
 */
export function useImportableIntegrations() {
  const { space } = useSpace();
  const query = useQuery(availableIntegrationsQueryOptions(browserApi, space.id));

  const importable = (query.data ?? []).filter((entry) => entry.integration_type === "sharepoint");
  const integrations = space.personal
    ? importable.filter((entry) => entry.auth_type === "user_oauth" || !entry.connected)
    : importable.filter((entry) => entry.connected && entry.auth_type === "tenant_app");

  return { integrations, isPending: query.isPending, query };
}

/**
 * One integration to import from, as a radio: the choice is exclusive. One
 * that is not connected cannot be chosen, and says where to connect it.
 */
function integrationOption(integration: UserIntegration, t: ReturnType<typeof useTranslations>) {
  return (
    <RadioListItem
      key={integration.tenant_integration_id}
      value={integration.tenant_integration_id}
      isDisabled={!integration.connected}
      label={<span className="font-semibold wrap-anywhere">{integration.name}</span>}
      description={
        <>
          {integration.auth_type === "tenant_app" ? t("organization") : t("personal")}
          {!integration.connected && (
            <span className="block">
              {t("enable_integration_in_account_settings", { name: integration.name })}
            </span>
          )}
        </>
      }
    />
  );
}

type ImportStep = "start" | "choose" | { connection: UserIntegration; fromPicker: boolean };

export function ImportKnowledgeDialog({
  open,
  onOpenChange
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const t = useTranslations();
  const { space } = useSpace();
  const { integrations, query } = useImportableIntegrations();
  const { can } = useAppContext();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [step, setStep] = useState<ImportStep>("start");

  const firstConnected = integrations.find((entry) => entry.connected) ?? null;
  const selected =
    integrations.find((entry) => entry.tenant_integration_id === selectedId) ?? firstConnected;

  // Pin the connection for this opening. A background refresh must never redirect a draft.
  if (!open && step !== "start") {
    setStep("start");
  } else if (open && step === "start" && query.data) {
    setStep(
      integrations.length === 1 && firstConnected
        ? { connection: firstConnected, fromPicker: false }
        : "choose"
    );
  }
  const importing = typeof step === "object";
  const connection = importing ? step.connection : selected;
  const setup = integrationSetupAction({
    importableCount: 0,
    personal: space.personal,
    organization: space.organization,
    isAdmin: can("admin")
  });
  const settingsHref = setup.kind === "link" ? setup.href : null;

  return (
    <>
      <Dialog open={open && !importing} onOpenChange={onOpenChange}>
        <DialogContent className="grid-cols-[minmax(0,1fr)]">
          <DialogHeader>
            <DialogTitle>{t("import_choose_connection")}</DialogTitle>
          </DialogHeader>
          <div className="flex flex-col gap-2">
            <QueryStateBoundary query={query} rows={2} loadingLabel={t("loading_integrations")}>
              {() =>
                integrations.length === 0 ? (
                  <div className="flex flex-col items-center gap-3 py-8 text-center text-sm">
                    <p className="text-ax-text-secondary">{t("no_integrations_available")}</p>
                    {setup.kind === "link" ? (
                      <AstryxButton label={t("configure_integrations")} href={setup.href} />
                    ) : setup.kind === "message" ? (
                      <p>{t(setup.messageKey)}</p>
                    ) : null}
                  </div>
                ) : (
                  <RadioList
                    label={t("integrations")}
                    isLabelHidden
                    value={selected?.tenant_integration_id ?? ""}
                    onChange={setSelectedId}
                  >
                    {integrations.map((integration) => integrationOption(integration, t))}
                  </RadioList>
                )
              }
            </QueryStateBoundary>
          </div>
          {settingsHref && integrations.length > 0 && (
            <Link
              href={settingsHref}
              className="text-ax-text-secondary inline-flex min-h-6 w-fit items-center text-sm underline pointer-coarse:min-h-11"
            >
              {t("configure_integrations")}
            </Link>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {t("cancel")}
            </Button>
            <Button
              disabled={!selected?.connected}
              onClick={() =>
                selected?.connected && setStep({ connection: selected, fromPicker: true })
              }
            >
              {t("continue")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {connection && (
        <SharePointImportDialog
          open={open && importing}
          onOpenChange={onOpenChange}
          onBack={importing && step.fromPicker ? () => setStep("choose") : undefined}
          integration={connection}
        />
      )}
    </>
  );
}
