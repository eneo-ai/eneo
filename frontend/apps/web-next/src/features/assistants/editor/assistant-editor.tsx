import { useSuspenseQuery } from "@tanstack/react-query";
import {
  BookOpen,
  BookOpenCheck,
  Globe,
  KeyRound,
  MessageSquare,
  MessageSquareCode,
  Network,
  Paperclip,
  Play,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Wrench
} from "lucide-react";
import Link from "@/lib/link";
import { useTranslations } from "use-intl";
import { ResourceEditor, EditorSaveBar, useEditorChanges } from "@/features/spaces/resource-editor";
import {
  SectionedSettings,
  type SettingsSection
} from "@/components/composites/sectioned-settings";
import { Button as AstryxButton } from "@astryxdesign/core/Button";
import { Button } from "@/components/ui/button";
import { browserApi } from "@/lib/api/browser";
import { ResourceApiKeysSection } from "@/features/api-keys/resource-api-keys-section";
import { editorSummaries } from "@/features/spaces/editor-summaries";
import {
  EditorHeader,
  useCreatedAnnouncement,
  useEditorPhoneIndex
} from "@/features/spaces/editor-header";
import { useJustCreated } from "@/features/spaces/just-created";
import { useSpace } from "@/features/spaces/use-space";
import { AssistantWidgetSection } from "@/features/widget/admin/assistant-widget-section";
import { SkillBindingsSection } from "@/features/skills/skill-bindings-section";
import { useCanAttachSkills } from "@/features/skills/use-can-attach-skills";
import { chatPartnerHref } from "../assistants";
import { AiSection } from "./ai-section";
import { useAssistantAiDraft } from "./use-assistant-ai-draft";
import { GeneralSection } from "./general-section";
import { AttachmentsSection } from "./attachments-section";
import { CapabilitiesSection, selectedCapabilities } from "./capabilities-section";
import { InstructionsSection } from "./instructions-section";
import { KnowledgeSection } from "./knowledge-section";
import { McpSection } from "./mcp-section";
import { PublishingSection } from "./publishing-section";
import { SpecialistsSection } from "./specialists-section";
import { SecuritySection } from "./security-section";
import { assistantQueryOptions, type Assistant, useUpdateAssistant } from "./use-assistant";

export function AssistantEditor({ assistantId }: { assistantId: string }) {
  const update = useUpdateAssistant(assistantId);
  return (
    <ResourceEditor key={assistantId} save={update.mutateAsync}>
      <AssistantEditorContent assistantId={assistantId} />
    </ResourceEditor>
  );
}

function AssistantEditorContent({ assistantId }: { assistantId: string }) {
  const t = useTranslations();
  const { space, routeId } = useSpace();
  const canAttachSkills = useCanAttachSkills();
  const { data: assistant } = useSuspenseQuery(assistantQueryOptions(browserApi, assistantId));
  const ai = useAssistantAiDraft(assistant);
  const preview = { ...assistant, completion_model: ai.model ?? assistant.completion_model };
  const changes = useEditorChanges();
  const created = useJustCreated("assistant", assistantId);
  useCreatedAnnouncement(created, t("assistant_created_announcement"));

  const chatHref = chatPartnerHref(routeId, { ...assistant, type: "assistant" as const });

  const permissions = assistant.permissions ?? [];
  const hasPublishing = permissions.includes("publish") || permissions.includes("insight_toggle");
  const summary = editorSummaries(t);
  const content = t("editor_group_content");
  const model = t("editor_group_model");
  const access = t("editor_group_access");

  const sections: SettingsSection[] = [
    {
      id: "general",
      label: t("general"),
      icon: SlidersHorizontal,
      group: content,
      summary: summary.description(changes.description ?? assistant.description),
      node: <GeneralSection assistant={assistant} focusName={created} />
    },
    {
      id: "instructions",
      label: t("instructions"),
      icon: MessageSquare,
      group: content,
      summary: summary.instructions(changes.prompt?.text ?? assistant.prompt?.text),
      node: (
        <InstructionsSection
          assistant={assistant}
          contextModel={ai.effectiveModel}
          modelConfirmed={ai.confirmed}
        />
      )
    },
    {
      id: "knowledge",
      label: t("knowledge"),
      icon: BookOpen,
      group: content,
      summary: summary.sources(
        (changes.groups?.length ?? assistant.groups.length) +
          (changes.websites?.length ?? assistant.websites.length) +
          (changes.integration_knowledge_list?.length ??
            assistant.integration_knowledge_list.length)
      ),
      node: (
        <KnowledgeSection
          assistant={assistant}
          modelSupportsTools={ai.toolModel?.supports_tool_calling === true}
        />
      )
    },
    ...(canAttachSkills && (!space.personal || space.default_assistant?.id !== assistant.id)
      ? [
          {
            id: "skills",
            label: t("skills"),
            icon: BookOpenCheck,
            group: content,
            node: (
              <SkillBindingsSection
                resource="assistant"
                resourceId={assistant.id}
                canEdit={permissions.includes("edit")}
              />
            )
          }
        ]
      : []),
    {
      id: "mcp",
      label: t("mcp_servers"),
      icon: Wrench,
      group: content,
      summary: summary.chosen(changes.mcp_servers?.length ?? assistant.mcp_servers?.length ?? 0),
      node: <McpSection assistant={preview} />
    },
    {
      id: "specialists",
      label: t("specialists"),
      icon: Network,
      group: content,
      summary: summary.chosen(changes.specialists?.length ?? assistant.specialists?.length ?? 0),
      node: (
        <SpecialistsSection
          key={assistant.id}
          assistant={assistant}
          supportsTools={ai.toolModel?.supports_tool_calling === true}
          savedModelSupportsTools={ai.savedToolModel?.supports_tool_calling === true}
        />
      )
    },
    {
      id: "attachments",
      label: t("attachments"),
      icon: Paperclip,
      group: content,
      summary: summary.files(changes.attachments?.length ?? assistant.attachments.length),
      node: <AttachmentsSection assistant={assistant} model={ai.toolModel} />
    },
    {
      id: "ai",
      label: t("ai_settings"),
      icon: Sparkles,
      group: model,
      summary: summary.model(preview.completion_model),
      node: <AiSection assistant={assistant} draft={ai} />
    },
    {
      id: "capabilities",
      label: t("capabilities"),
      icon: Globe,
      group: model,
      summary: summary.chosen(
        changes.enabled_capabilities?.length ?? selectedCapabilities(assistant).length
      ),
      node: <CapabilitiesSection assistant={preview} />
    },
    {
      id: "security",
      label: t("security_and_privacy"),
      icon: ShieldCheck,
      group: access,
      summary: summary.retention(
        "data_retention_days" in changes
          ? changes.data_retention_days
          : assistant.data_retention_days
      ),
      node: <SecuritySection assistant={assistant} />
    },
    {
      id: "api-keys",
      label: t("api_keys"),
      icon: KeyRound,
      group: access,
      node: (
        <ResourceApiKeysSection
          scopeType="assistant"
          scopeId={assistant.id}
          resourceName={assistant.name}
        />
      )
    },
    ...(permissions.includes("edit")
      ? [
          {
            id: "widget",
            label: t("widget_admin_title"),
            icon: MessageSquareCode,
            group: access,
            node: <AssistantWidgetSection assistantId={assistant.id} />
          }
        ]
      : []),
    ...(hasPublishing
      ? [
          {
            id: "publishing",
            label: t("publishing"),
            icon: Send,
            group: access,
            summary: summary.publishing(assistant.published),
            node: <PublishingSection assistant={assistant} />
          }
        ]
      : [])
  ];

  const test = (
    <Button asChild size="sm">
      <Link href={chatHref}>
        <Play className="size-4" />
        {t("test")}
      </Link>
    </Button>
  );
  const phone = useEditorPhoneIndex({
    section: "assistants",
    name: assistant.name,
    actions: (
      <AstryxButton
        href={chatHref}
        variant="secondary"
        icon={<Play aria-hidden="true" className="size-4" />}
        label={t("test")}
      />
    ),
    created
  });

  return (
    <SectionedSettings
      footer={<EditorSaveBar />}
      navigationLabel={t("editor_sections_label")}
      sections={sections}
      phone={phone}
      header={<EditorHeader section="assistants" name={assistant.name} actions={test} />}
    />
  );
}

export type { Assistant };
