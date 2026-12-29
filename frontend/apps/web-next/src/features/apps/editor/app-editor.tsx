import { useSuspenseQuery } from "@tanstack/react-query";
import {
  BookOpenCheck,
  KeyRound,
  MessageSquare,
  Paperclip,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  TextCursorInput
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
import { SkillBindingsSection } from "@/features/skills/skill-bindings-section";
import { useCanAttachSkills } from "@/features/skills/use-can-attach-skills";
import { appQueryOptions } from "../apps";
import { AttachmentsSection } from "./attachments-section";
import { AiSection } from "./ai-section";
import { GeneralSection } from "./general-section";
import { InputSection } from "./input-section";
import { InstructionsSection } from "./instructions-section";
import { PublishingSection } from "./publishing-section";
import { SecuritySection } from "./security-section";
import { useUpdateApp } from "./use-app";

export function AppEditor({ appId }: { appId: string }) {
  const update = useUpdateApp(appId);
  return (
    <ResourceEditor key={appId} save={update.mutateAsync}>
      <AppEditorContent appId={appId} />
    </ResourceEditor>
  );
}

function AppEditorContent({ appId }: { appId: string }) {
  const t = useTranslations();
  const { routeId } = useSpace();
  const canAttachSkills = useCanAttachSkills();
  const { data: app } = useSuspenseQuery(appQueryOptions(browserApi, appId));
  const changes = useEditorChanges();
  const created = useJustCreated("app", appId);
  useCreatedAnnouncement(created, t("app_created_announcement"));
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
      summary: summary.description(changes.description ?? app.description),
      node: <GeneralSection app={app} focusName={created} />
    },
    {
      id: "input",
      label: t("input"),
      icon: TextCursorInput,
      group: content,
      node: <InputSection app={app} />
    },
    {
      id: "instructions",
      label: t("instructions"),
      icon: MessageSquare,
      group: content,
      summary: summary.instructions(changes.prompt?.text ?? app.prompt?.text),
      node: <InstructionsSection app={app} />
    },
    ...(canAttachSkills
      ? [
          {
            id: "skills",
            label: t("skills"),
            icon: BookOpenCheck,
            group: content,
            node: (
              <SkillBindingsSection
                resource="app"
                resourceId={app.id}
                canEdit={app.permissions?.includes("edit") ?? false}
              />
            )
          }
        ]
      : []),
    {
      id: "attachments",
      label: t("attachments"),
      icon: Paperclip,
      group: content,
      summary: summary.files(changes.attachments?.length ?? app.attachments.length),
      node: <AttachmentsSection app={app} />
    },
    {
      id: "ai",
      label: t("ai_settings"),
      icon: Sparkles,
      group: model,
      summary: summary.model(app.completion_model),
      node: <AiSection app={app} />
    },
    {
      id: "security",
      label: t("security_and_privacy"),
      icon: ShieldCheck,
      group: access,
      summary: summary.retention(
        "data_retention_days" in changes ? changes.data_retention_days : app.data_retention_days
      ),
      node: <SecuritySection app={app} />
    },
    ...((app.permissions ?? []).includes("edit")
      ? [
          {
            id: "api-keys",
            label: t("api_keys"),
            icon: KeyRound,
            group: access,
            node: (
              <ResourceApiKeysSection scopeType="app" scopeId={app.id} resourceName={app.name} />
            )
          }
        ]
      : []),
    ...((app.permissions ?? []).includes("publish")
      ? [
          {
            id: "publishing",
            label: t("publishing"),
            icon: Send,
            group: access,
            summary: summary.publishing(app.published),
            node: <PublishingSection app={app} />
          }
        ]
      : [])
  ];

  const done = (
    <Button asChild variant="outline" size="sm">
      <Link href={`/spaces/${routeId}/apps/${app.id}`}>{t("done")}</Link>
    </Button>
  );
  const phone = useEditorPhoneIndex({
    section: "apps",
    name: app.name,
    actions: (
      <AstryxButton
        href={`/spaces/${routeId}/apps/${app.id}`}
        variant="secondary"
        label={t("done")}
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
      header={<EditorHeader section="apps" name={app.name} actions={done} />}
    />
  );
}
