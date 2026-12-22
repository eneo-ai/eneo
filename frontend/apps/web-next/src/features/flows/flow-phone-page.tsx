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
 * Phones start with runs and a docked start button. People with edit access
 * can open the same workspace as on larger screens, even for a published flow.
 */
export function FlowPhonePage({
  flowId,
  onOpenWorkspace,
  onStart,
  runButtonRef,
  retentionOpen,
  onRetentionOpenChange
}: {
  flowId: string;
  onOpenWorkspace: () => void;
  onStart: () => void;
  runButtonRef: Ref<HTMLButtonElement>;
  retentionOpen: boolean;
  onRetentionOpenChange: (open: boolean) => void;
}) {
  const t = useTranslations();
  const { routeId, space } = useSpace();
  const settingsHeadingId = useId();
  const workspaceHintId = useId();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const { data: flow } = useSuspenseQuery(flowQueryOptions(browserApi, flowId));
  const isPublished = flow.published_version != null;
  const canRun = isPublished && flow.permissions.can_run;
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
          <span>
            <FlowStatusBadge publishedVersion={flow.published_version} />
          </span>
          {flow.permissions.can_edit ? (
            <div className="flex flex-col items-start gap-1">
              <Button
                label={t("flow_phone_open_workspace")}
                aria-describedby={workspaceHintId}
                variant="secondary"
                onClick={onOpenWorkspace}
              />
              <Text id={workspaceHintId} as="p" type="supporting" className="m-0">
                {t("flow_phone_workspace_hint")}
              </Text>
            </div>
          ) : null}
        </header>
        {flow.permissions.can_view_runs ? (
          <FlowRunsList
            flowId={flow.id}
            spaceRouteId={routeId}
            publishedVersion={flow.published_version ?? null}
          />
        ) : !isPublished ? (
          <Text as="p" type="supporting" className="m-0">
            {t("flow_runs_empty_description_unpublished")}
          </Text>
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
