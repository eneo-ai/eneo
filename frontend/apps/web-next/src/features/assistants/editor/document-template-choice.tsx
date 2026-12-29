import { Collapsible } from "@/components/astryx/collapsible";
import { RadioList, RadioListItem } from "@astryxdesign/core/RadioList";
import { Selector } from "@astryxdesign/core/Selector";
import { blockingError, ListError, RefreshError } from "@/components/composites/query-state";
import { LoadingState } from "@/components/composites/loading-state";
import { useEditorField } from "@/features/spaces/resource-editor";
import type { Schema } from "@/lib/api/models";
import { useRef } from "react";
import { useFocusRescue } from "@/lib/focus-rescue";
import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { availableDocumentTemplatesQueryOptions } from "@/features/document-templates/document-templates";
import { browserApi } from "@/lib/api/browser";
import type { Assistant } from "./use-assistant";

type Choice = Schema<"DocumentTemplateChoicePublic">;

/** The template followed by this assistant's Word and PDF output. */
export function AssistantDocumentTemplateChoice({
  assistant,
  enabled = true
}: {
  assistant: Assistant;
  enabled?: boolean;
}) {
  const t = useTranslations();
  const statusTarget = useRef<HTMLParagraphElement>(null);
  const rescue = useFocusRescue();
  const templates = useQuery({ ...availableDocumentTemplatesQueryOptions(browserApi), enabled });
  const editable = assistant.permissions?.includes("edit") ?? false;
  const { value: choice, setValue } = useEditorField({
    key: "assistant-document-template",
    enabled,
    value: assistant.document_template,
    equals: (a, b) => a?.mode === b?.mode && a?.template_id === b?.template_id,
    patch: (document_template) => ({ document_template })
  });
  if (!enabled) return null;
  const options = templates.data?.items;
  const selected = options?.find((template) => template.id === choice?.template_id);
  const defaultName =
    options?.find((template) => template.is_default)?.name ?? t("document_template_builtin_name");
  const status =
    choice?.mode === "builtin"
      ? t("document_template_status", { name: t("document_template_builtin_name") })
      : choice?.mode === "selected" && selected
        ? t("document_template_status", { name: selected.name })
        : options
          ? t("document_template_status_default", { name: defaultName })
          : t("document_template_status", {
              name: t(
                choice?.mode === "selected"
                  ? "document_template_choice_selected"
                  : "document_template_choice_default"
              )
            });
  async function retryTemplates() {
    const result = await templates.refetch();
    if (!result.isError) rescue(statusTarget.current);
    return result;
  }
  function choose(value: Choice) {
    if (!editable) return;
    setValue(value);
  }
  function setMode(mode: string) {
    if (mode === "selected") {
      const target = selected ?? options?.find((template) => template.is_default) ?? options?.[0];
      if (target) choose({ mode, template_id: target.id });
    } else if (mode === "default" || mode === "builtin") choose({ mode, template_id: null });
  }
  return (
    <div id="assistant-document-template" className="ms-8 mt-2">
      <p ref={statusTarget} tabIndex={-1} className="text-ax-text-secondary text-sm">
        {status}
      </p>
      {blockingError(templates) ? (
        <ListError
          error={templates.error}
          isRetrying={templates.isFetching}
          onRetry={() => void retryTemplates()}
        />
      ) : templates.isPending ? (
        <LoadingState variant="text" rows={1} />
      ) : (
        <RefreshError queries={[{ ...templates, refetch: retryTemplates }]} />
      )}
      {editable ? (
        <Collapsible trigger={t("document_template_change")} defaultIsOpen={false}>
          <div className="bg-ax-sunken rounded-ax-inner p-3">
            <RadioList
              label={t("document_template_choice_label")}
              value={choice?.mode ?? "default"}
              onChange={setMode}
              size="sm"
            >
              <RadioListItem
                value="default"
                label={t("document_template_choice_default")}
                description={options ? defaultName : undefined}
              />
              <RadioListItem
                value="selected"
                label={t("document_template_choice_selected")}
                isDisabled={!options?.length}
              />
              <RadioListItem value="builtin" label={t("document_template_choice_builtin")} />
            </RadioList>
            {choice?.mode === "selected" && options && options.length > 0 && (
              <Selector
                label={t("document_template_choice_selected")}
                value={choice.template_id ?? ""}
                options={options.map((template) => ({ value: template.id, label: template.name }))}
                onChange={(template_id) => choose({ mode: "selected", template_id })}
                size="sm"
                width="100%"
              />
            )}
            {options?.length === 0 && (
              <p className="text-ax-text-secondary mt-2 text-xs">
                {t("document_template_choice_none_available")}
              </p>
            )}
            <p className="text-ax-text-secondary mt-2 text-sm">
              {t("document_template_choice_help")}
            </p>
          </div>
        </Collapsible>
      ) : (
        <p className="text-ax-text-secondary mt-1 text-xs">
          {t("document_template_choice_read_only")}
        </p>
      )}
    </div>
  );
}
