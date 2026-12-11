import { Button } from "@astryxdesign/core/Button";
import { useCollator } from "@astryxdesign/core/i18n";
import { SharePointDemoButton } from "@/features/integrations/sharepoint-demo";
import { SharePointDemoSource } from "./sharepoint-demo-source";
import { SharePointImportDemo } from "./import/sharepoint-import";
import { Plug } from "lucide-react";
import { useTranslations } from "use-intl";
import { useState } from "react";
import type { TableName } from "@/components/astryx/table";
import { EmptyState } from "@/components/composites/empty-state";
import { DockedActions } from "@/components/shell/docked-actions";
import { AREA_HUES } from "@/components/composites/icon-tile";
import { useAppContext } from "@/components/providers/app-context";
import { useSpace } from "@/features/spaces/use-space";
import { embeddingModelGroupTitle } from "../embedding-model-label";
import { embeddingModelsInUse } from "../knowledge";
import { NoCreatePermissionInfo } from "../no-create-permission-info";
import { IntegrationsBetaNotice } from "../notices";
import { ImportKnowledgeDialog, useImportableIntegrations } from "./import/import-dialog";
import { integrationSetupAction } from "./setup-action";
import { SourcesList, type SourceGroup } from "./sources-table";
import { groupIntegrationSources } from "./sources";
import { useSyncProgress } from "./use-sync-progress";
import { useSectionHeadingLevels } from "@/features/spaces/frame/space-frame";

/** Whether this user can import, connect an integration first, or only read why not. */
function useIntegrationSetup() {
  const { space } = useSpace();
  const { can } = useAppContext();
  const { integrations } = useImportableIntegrations();
  return integrationSetupAction({
    importableCount: integrations.length,
    personal: space.personal,
    organization: space.organization,
    isAdmin: can("admin")
  });
}

/** Import from a connected integration, or where to connect one first. */
function ImportAction({
  action,
  onImport
}: {
  action: ReturnType<typeof integrationSetupAction>;
  onImport: () => void;
}) {
  const t = useTranslations();

  if (action.kind === "import") {
    return <Button label={t("import_knowledge")} variant="primary" onClick={onImport} />;
  }
  if (action.kind === "link") {
    return <Button label={t("configure_integrations")} href={action.href} />;
  }
  return <p className="text-ax-text-secondary text-sm">{t(action.messageKey)}</p>;
}

type IntegrationsTabProps = {
  canCreate: boolean;
  integrationRequestFormUrl?: string;
  fixtureParam?: string | null;
  name: TableName;
};

/** The recovery exercise has its own lifecycle and never subscribes to live source progress. */
export function IntegrationsTab(props: IntegrationsTabProps) {
  const { settings } = useAppContext();
  const enabled = !!settings.sharepoint_fixture_mode_available;
  if (enabled && props.canCreate && props.fixtureParam === "recovery") {
    return <SharePointDemoSource />;
  }
  return <IntegrationSourcesTab {...props} enabled={enabled} />;
}

/** The integrations tab; `name` (its tab, or its name on a phone) names an ungrouped table. */
function IntegrationSourcesTab({
  canCreate,
  integrationRequestFormUrl,
  fixtureParam = null,
  name,
  enabled
}: IntegrationsTabProps & { enabled: boolean }) {
  const t = useTranslations();
  // Under the page's title: an h2 beside the sidebar, an h3 under a phone's space header.
  const headingLevel = useSectionHeadingLevels().sub;
  const collator = useCollator();
  const [demo, setDemo] = useState<string | null>(null);
  const [showImport, setShowImport] = useState(false);
  const { space } = useSpace();

  const items = space.knowledge.integration_knowledge_list.items.filter(
    (item) => item.space_id === space.id
  );
  const sources = groupIntegrationSources(items, collator.compare);
  const { progress, queued, loaded: progressLoaded } = useSyncProgress();
  const models = embeddingModelsInUse(items, space.embedding_models);
  const grouped =
    models.length > 1 ||
    space.embedding_models.length > 1 ||
    models.some((model) => !model.inSpace);
  const groups: SourceGroup[] = grouped
    ? models.flatMap((model) => {
        const modelSources = sources.filter((source) => source.embeddingModelId === model.id);
        return modelSources.length === 0
          ? []
          : [
              {
                key: model.id,
                heading: embeddingModelGroupTitle(model, model.inSpace, t),
                sources: modelSources
              }
            ];
      })
    : [{ key: "all", heading: null, sources }];
  const setup = useIntegrationSetup();
  // A button or link is the tab's primary action (docked on a phone); a
  // message saying why there is none stays in the page.
  const actions = (
    <>
      {fixtureParam === null ? (
        <ImportAction action={setup} onImport={() => setShowImport(true)} />
      ) : (
        <Button
          label={t("import_knowledge")}
          isDisabled={!enabled}
          onClick={() => setDemo(fixtureParam)}
        />
      )}
      {enabled && fixtureParam === null && (
        <SharePointDemoButton onClick={() => setDemo("representative")} />
      )}
    </>
  );
  const action = !canCreate ? (
    <NoCreatePermissionInfo resourceType={t("resource_integrations")} />
  ) : setup.kind === "message" && !enabled && fixtureParam === null ? (
    actions
  ) : (
    <DockedActions label={t("space_knowledge_actions")}>{actions}</DockedActions>
  );

  return (
    <div className="flex flex-col gap-4">
      {integrationRequestFormUrl ? (
        <IntegrationsBetaNotice integrationRequestFormUrl={integrationRequestFormUrl} />
      ) : null}
      {enabled && canCreate && demo !== null && (
        <SharePointImportDemo initialScenario={demo} onClose={() => setDemo(null)} />
      )}
      <ImportKnowledgeDialog
        open={showImport && fixtureParam === null}
        onOpenChange={setShowImport}
      />
      {items.length === 0 ? (
        // Nothing to list yet: the empty state carries the one action.
        <EmptyState
          icon={<Plug />}
          hue={AREA_HUES.knowledge}
          title={t("fix_integrations_empty_title")}
          description={t("space_integrations_empty_description")}
          headingLevel={headingLevel}
          actions={action}
        />
      ) : (
        <>
          {/* contents on a phone: the docked action leaves the flow, adding no gap. */}
          <div className="phone:contents flex flex-wrap justify-end gap-2">{action}</div>
          <SourcesList
            groups={groups}
            progress={progress}
            queued={queued}
            progressLoaded={progressLoaded}
            name={name}
          />
        </>
      )}
    </div>
  );
}
