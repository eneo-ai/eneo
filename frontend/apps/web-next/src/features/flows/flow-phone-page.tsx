import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Text } from "@astryxdesign/core/Text";
import { useSuspenseQuery } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useTranslations } from "use-intl";
import { useId, useState, type Ref } from "react";
import { Collapsible } from "@/components/astryx/collapsible";
import { DockedActions } from "@/components/shell/docked-actions";
import { PageBar } from "@/components/shell/page-bar";
import { browserApi } from "@/lib/api/browser";
import { useSpace } from "@/features/spaces/use-space";
import { flowQueryOptions } from "./flows-api";
import {
  FlowRetentionDialog,
  FlowRetentionFoldedLine,
  useFlowRetentionAccess
} from "./flow-retention";
import { SettingsSummary } from "./flow-settings";
import { flowKindLine } from "./flow-labels";
import { FlowStatusBadge } from "./flow-status";
import { FlowRunsList } from "./runs/runs-list";

/**
 * A flow on a phone (version 1: run it and read its runs; building one is for
 * a computer): its name, what it takes and gives and which version runs, its
 * runs, then how it is set up, folded (what it is for among that, so the
 * header does not say it too), and "Kör flödet" docked under the thumb (the
 * form it opens is the flow page's). The steps and the flow's chat are not
 * here: the definition is edited on a computer. Only the retention time
 * changes here, as it is one field outside the definition. FlowPage
 * shows it only on a phone held either way (HANDHELD_QUERY), a phone's layout,
 * so its chrome is the phone's: the page bar and the dock.
 */
export function FlowPhonePage({
  flowId,
  onStart,
  runButtonRef,
  retentionOpen,
  onRetentionOpenChange
}: {
  flowId: string;
  onStart: () => void;
  runButtonRef: Ref<HTMLButtonElement>;
  retentionOpen: boolean;
  onRetentionOpenChange: (open: boolean) => void;
}) {
  const t = useTranslations();
  const { routeId, space } = useSpace();
  const settingsHeadingId = useId();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const { data: flow } = useSuspenseQuery(flowQueryOptions(browserApi, flowId));
  const isPublished = flow.published_version != null;
  const canRun = isPublished && flow.permissions.can_run;
  const editHint = flow.permissions.can_edit ? t("flow_edit_on_desktop") : undefined;
  const kind = flowKindLine(flow, t);
  const retention = useFlowRetentionAccess(flow.permissions.can_edit);

  return (
    <div className="flex min-w-0 flex-1 flex-col">
      <PageBar until="phone" parent={{ label: t("flows"), href: `/spaces/${routeId}/flows` }} />
      <div className="flex flex-col gap-6 p-4">
        <header className="flex flex-col gap-2">
          <h1 className="text-ax-text text-2xl leading-tight font-semibold break-words">
            {flow.name}
          </h1>
          {kind ? <p className="text-ax-text-secondary m-0 text-sm">{kind}</p> : null}
          {isPublished ? (
            <span>
              <FlowStatusBadge publishedVersion={flow.published_version} />
            </span>
          ) : null}
          {isPublished && editHint ? (
            <Text as="p" type="supporting" display="block" className="m-0">
              {editHint}
            </Text>
          ) : null}
        </header>
        {!isPublished ? (
          <Banner
            status="info"
            title={t("flow_phone_not_published")}
            description={editHint}
            collapsible={false}
          />
        ) : null}
        {flow.permissions.can_view_runs ? (
          <FlowRunsList
            flowId={flow.id}
            spaceRouteId={routeId}
            publishedVersion={flow.published_version ?? null}
          />
        ) : null}
        <section aria-labelledby={settingsHeadingId}>
          <Collapsible
            isOpen={settingsOpen}
            onOpenChange={setSettingsOpen}
            chevronPosition="start"
            trigger={
              <span id={settingsHeadingId} className="text-ax-text py-1 text-lg font-semibold">
                {t("flows_settings_heading")}
              </span>
            }
          >
            <div className="pt-3">
              <SettingsSummary
                flow={flow}
                transcription={{
                  models: space.transcription_models,
                  services: space.transcription_services ?? []
                }}
                classification={space.security_classification}
                personalSpace={space.personal}
                // The toggle is a button, which a heading cannot hold, so its sections
                // are the page's second level.
                headingLevel={2}
                retentionAction={
                  retention.mayChange ? (
                    <Button
                      label={t("flows_retention_change")}
                      width="100%"
                      onClick={() => onRetentionOpenChange(true)}
                    />
                  ) : undefined
                }
                spaceRetentionHref={retention.spaceSettingsHref}
              />
            </div>
          </Collapsible>
          {/* Folded, the settings still say whether runs are removed, in line with the toggle's text:
              the indent is the leading chevron's box plus its gap, as the Collapsible sizes them. */}
          {settingsOpen ? null : (
            <FlowRetentionFoldedLine
              flow={flow}
              personalSpace={space.personal}
              className="text-ax-text-secondary m-0 ps-[calc(var(--text-large-size)_+_var(--spacing-2))] text-sm"
            />
          )}
        </section>
        <FlowRetentionDialog
          flow={flow}
          open={retentionOpen}
          onOpenChange={onRetentionOpenChange}
          personalSpace={space.personal}
          spaceSettingsHref={retention.spaceSettingsHref}
        />
      </div>
      {canRun ? (
        <DockedActions label={t("flow_phone_actions")}>
          <Button
            ref={runButtonRef}
            label={t("flow_runs_start")}
            variant="primary"
            icon={<Play aria-hidden="true" />}
            onClick={onStart}
          />
        </DockedActions>
      ) : null}
    </div>
  );
}
