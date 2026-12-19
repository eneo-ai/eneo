import { Banner } from "@astryxdesign/core/Banner";
import { Link } from "@astryxdesign/core/Link";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useEffect } from "react";
import { useLocale, useTranslations } from "use-intl";
import { Collapsible } from "@/components/astryx/collapsible";
import { structuredInputFor } from "./run-contract";
import { docsUrl } from "@/lib/docs";
import { inputSourceLabel, outputModeLabel } from "../editor/step-labels";
import { stepName } from "../flow-steps";
import type { FlowPublic } from "../flows-api";
import type { RunContract } from "./runs-api";

export function JsonInputGuidance({
  flow,
  contract,
  current
}: {
  flow: FlowPublic;
  contract: RunContract;
  current: boolean;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const steps =
    flow.permissions.can_edit && flow.id === contract.flow_id
      ? contract.json_input_steps
      : undefined;
  const editableInput = !!structuredInputFor(contract);
  const title = t("flow_runs_json_input_title");
  const description = steps?.length
    ? t("flow_runs_json_editor_help", { version: contract.published_flow_version })
    : t("flow_runs_json_input_help");
  const announce = useAnnounce();
  useEffect(() => {
    if (!editableInput && current) announce(title + ". " + description);
  }, [announce, editableInput, current, title, description]);
  if (editableInput && (!current || !steps?.length)) return null;
  if (!current || !steps?.length) {
    return <Banner status="info" title={title} description={description} collapsible={false} />;
  }

  // A draft can be reordered without changing its published version.
  const workspace = new Map(flow.steps.map((step) => [step.id, step]));
  const rows = steps.map(({ step_id, step_order, in_request }) => {
    const candidate = workspace.get(step_id);
    const match =
      flow.published_version === contract.published_flow_version &&
      candidate?.step_order === step_order
        ? candidate
        : null;
    return { id: step_id, order: step_order, match, inRequest: in_request };
  });

  const details = (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-2">
        {rows.some(({ match }) => !match) && (
          <p className="text-ax-text-secondary m-0 text-sm">{t("flow_runs_json_changed")}</p>
        )}
        <ul className="divide-ax-border m-0 list-none divide-y p-0">
          {rows.map(({ id, order, match, inRequest }) => {
            const name = match && stepName(match);
            const label = t("flow_runs_input_label_step", {
              order,
              label: t(inRequest ? "flow_runs_json_request" : "flow_runs_json_read")
            });
            return (
              <li key={id} className="py-1">
                {match ? (
                  <Collapsible
                    defaultIsOpen={false}
                    chevronPosition="start"
                    trigger={
                      <span className="block py-2 text-start text-sm font-medium wrap-anywhere pointer-coarse:py-3">
                        {label}
                      </span>
                    }
                  >
                    <div className="pt-2 pb-3 text-sm">
                      <MetadataList title={t("flow_runs_json_workspace")}>
                        {name && (
                          <MetadataListItem label={t("flow_step_name")}>
                            <span className="wrap-anywhere">{name}</span>
                          </MetadataListItem>
                        )}
                        <MetadataListItem label={t("flow_step_editor_input_source")}>
                          {inputSourceLabel(match.input_source, t)}
                        </MetadataListItem>
                        <MetadataListItem label={t("flow_step_output_mode")}>
                          {outputModeLabel(match.output_mode, t)}
                        </MetadataListItem>
                      </MetadataList>
                    </div>
                  </Collapsible>
                ) : (
                  <p className="text-ax-text m-0 py-2 text-sm">{label}</p>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <div className="flex flex-col items-start gap-1 text-sm">
        <p className="text-ax-text-secondary m-0 max-w-prose">
          {t("flow_runs_json_tip", {
            settings: t("flows_settings_edit"),
            form: t("flows_form_heading")
          })}
        </p>
        <Link
          href={docsUrl("guides/flows-api-guide", locale, "get-the-run-contract")}
          isExternalLink
          hasUnderline
          newTabLabel={t("chat_opens_in_new_tab")}
          className="pointer-coarse:min-h-11"
        >
          {t("flow_runs_json_guide")}
        </Link>
      </div>
    </div>
  );
  const heading = t("flow_runs_json_steps");
  return editableInput ? (
    <Collapsible
      defaultIsOpen={false}
      trigger={
        <span className="block py-2 text-start text-sm font-medium pointer-coarse:py-3">
          {heading}
        </span>
      }
    >
      {details}
    </Collapsible>
  ) : (
    <div className="flex flex-col gap-4">
      <Banner status="info" title={title} description={description} collapsible={false} />
      <h3 className="text-ax-text m-0 text-base font-semibold">{heading}</h3>
      {details}
    </div>
  );
}
