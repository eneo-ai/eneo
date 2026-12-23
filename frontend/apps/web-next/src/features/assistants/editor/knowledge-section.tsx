import { useTranslations } from "use-intl";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useEditorField, useEditorChanges } from "@/features/spaces/resource-editor";
import { KnowledgePicker } from "@/features/knowledge/select/knowledge-picker";
import type { KnowledgeSelections } from "@/features/knowledge/select/logic";
import { RerankerRow } from "./reranker-row";
import type { Assistant } from "./use-assistant";
import { MaterialHandling } from "./material-handling";
import { useSpace } from "@/features/spaces/use-space";
import { assistantToolModel } from "./effective-config";

function toIds(selections: KnowledgeSelections): string {
  return JSON.stringify([
    selections.collections.map((item) => item.id).sort(),
    selections.websites.map((item) => item.id).sort(),
    selections.integrationKnowledge.map((item) => item.id).sort()
  ]);
}

/**
 * Current-space + organization knowledge pickers. Knowledge and MCP servers are
 * mutually exclusive: when MCP servers are active and no knowledge exists the
 * pickers are disabled (legacy data with both stays editable so the user can
 * resolve the conflict). The MCP picker is `McpSection` (mcp-section.tsx).
 */
export function KnowledgeSection({
  assistant,
  modelSupportsTools
}: {
  assistant: Assistant;
  modelSupportsTools?: boolean;
}) {
  const t = useTranslations();
  const { space } = useSpace();

  const changes = useEditorChanges();
  const { value: selections, setValue: handleChange } = useEditorField<KnowledgeSelections>({
    key: "knowledge",
    value: {
      collections: assistant.groups,
      websites: assistant.websites,
      integrationKnowledge: assistant.integration_knowledge_list
    },
    equals: (a, b) => toIds(a) === toIds(b),
    patch: (next) => ({
      groups: next.collections.map(({ id }) => ({ id })),
      websites: next.websites.map(({ id }) => ({ id })),
      integration_knowledge_list: next.integrationKnowledge.map(({ id }) => ({ id }))
    })
  });

  const hasAnyKnowledge =
    selections.collections.length +
      selections.websites.length +
      selections.integrationKnowledge.length >
    0;
  const hasAnyMcp = (changes.mcp_servers?.length ?? assistant.mcp_servers?.length ?? 0) > 0;
  const disabledByMcp = hasAnyMcp && !hasAnyKnowledge;

  const warning = disabledByMcp && (
    <p className="border-warning/30 bg-warning/10 text-warning rounded-md border px-3 py-2 text-sm">
      <span className="font-semibold">{t("warning")}:</span>{" "}
      {t("knowledge_disabled_when_mcp_active")}
    </p>
  );

  return (
    <SettingsGroup title={t("knowledge")}>
      <MaterialHandling
        assistant={assistant}
        modelSupportsTools={
          modelSupportsTools ??
          assistantToolModel(space.completion_models, assistant)?.supports_tool_calling === true
        }
      />
      <SettingsRow title={t("knowledge")} description={t("select_additional_knowledge")}>
        <div className="flex flex-col gap-2">
          {warning}
          <KnowledgePicker
            origin="personal"
            selections={selections}
            onChange={handleChange}
            disabled={disabledByMcp}
          />
        </div>
      </SettingsRow>
      <SettingsRow
        title={t("organization_knowledge")}
        description={t("organization_knowledge_description")}
      >
        <div className="flex flex-col gap-2">
          {warning}
          <KnowledgePicker
            origin="organization"
            selections={selections}
            onChange={handleChange}
            disabled={disabledByMcp}
          />
        </div>
      </SettingsRow>
      <RerankerRow assistant={assistant} />
    </SettingsGroup>
  );
}
