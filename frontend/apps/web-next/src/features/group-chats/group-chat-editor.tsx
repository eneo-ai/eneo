import { useMutation, useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { Bot, Play, Send, SlidersHorizontal, Wrench } from "lucide-react";
import Link from "@/lib/link";
import { useTranslations } from "use-intl";
import { useEffect, useRef, useState } from "react";
import { FieldProblem, fieldProblemProps } from "@/components/composites/field-problem";
import { EditorIconField } from "@/features/spaces/editor-icon-field";
import {
  ResourceEditor,
  EditorSaveBar,
  useEditorField,
  useEditorChanges
} from "@/features/spaces/resource-editor";
import {
  SectionedSettings,
  type SettingsSection
} from "@/components/composites/sectioned-settings";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { Badge } from "@/components/ui/badge";
import { Button as AstryxButton } from "@astryxdesign/core/Button";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { chatPartnerHref } from "@/features/assistants/assistants";
import { PublishDialog } from "@/features/assistants/publish-dialog";
import { editorSummaries } from "@/features/spaces/editor-summaries";
import {
  EditorHeader,
  useCreatedAnnouncement,
  useEditorPhoneIndex
} from "@/features/spaces/editor-header";
import { useJustCreated } from "@/features/spaces/just-created";
import { useSpace } from "@/features/spaces/use-space";
import { GroupChatAssistantList } from "./assistant-list";
import { GroupChatDeprecationBanner } from "./deprecation-notice";
import {
  groupChatQueryOptions,
  useUpdateGroupChat,
  type GroupChat,
  type GroupChatAssistant
} from "./use-group-chat";

function GeneralSection({
  groupChat,
  focusName = false
}: {
  groupChat: GroupChat;
  /**
   * The editor opened right after the group chat was created with a default
   * name: focus the name field with that name selected, so typing replaces it.
   */
  focusName?: boolean;
}) {
  const t = useTranslations();
  const nameRef = useRef<HTMLInputElement>(null);

  const name = useEditorField({
    key: "group-chat-name",
    value: groupChat.name,
    clean: (value) => value.trim(),
    patch: (name) => ({ name }),
    problem: (value) => (value.trim() ? undefined : t("editor_name_required"))
  });

  const nameProblem = name.value.trim() ? null : t("editor_name_required");
  useEffect(() => {
    if (!focusName) return;
    nameRef.current?.focus();
    nameRef.current?.select();
  }, [focusName]);

  return (
    <SettingsGroup title={t("general")}>
      <SettingsRow
        title={t("name")}
        description={t("give_group_chat_name_displayed_to_users")}
        htmlFor="group-chat-name"
      >
        <Input
          ref={nameRef}
          id="group-chat-name"
          value={name.value}
          onChange={(event) => name.setValue(event.target.value)}
          {...fieldProblemProps("group-chat-name", nameProblem)}
        />
        <FieldProblem id="group-chat-name" problem={nameProblem} />
      </SettingsRow>
      <SettingsRow title={t("avatar")} description={t("avatar_description")}>
        <EditorIconField iconId={groupChat.icon_id} />
      </SettingsRow>
    </SettingsGroup>
  );
}

function AssistantsSection({ groupChat }: { groupChat: GroupChat }) {
  const t = useTranslations();
  const selection = useEditorField<GroupChatAssistant[]>({
    key: "assistants",
    value: groupChat.tools.assistants,
    equals: (a, b) => JSON.stringify(a) === JSON.stringify(b),
    patch: (next) => ({
      tools: { assistants: next.map(({ id, user_description }) => ({ id, user_description })) }
    })
  });

  return (
    // Named as its section is in the editor's links and on a phone's index.
    <SettingsGroup title={t("assistants")}>
      <SettingsRow description={t("assistants_will_be_able_to_answer_questions")}>
        <GroupChatAssistantList selected={selection.value} onChange={selection.setValue} />
      </SettingsRow>
    </SettingsGroup>
  );
}

function AdvancedSection({ groupChat }: { groupChat: GroupChat }) {
  const t = useTranslations();
  const mentions = useEditorField({
    key: "mentions",
    value: groupChat.allow_mentions,
    patch: (allow_mentions) => ({ allow_mentions })
  });
  const labels = useEditorField({
    key: "labels",
    value: groupChat.show_response_label,
    patch: (show_response_label) => ({ show_response_label })
  });

  return (
    <SettingsGroup title={t("advanced_settings")}>
      <SettingsRow
        title={t("mentions")}
        description={t("allow_users_to_select_assistant_by_mentioning")}
      >
        <Label className="flex items-center justify-between gap-2 py-1 font-normal">
          {t("enable_mentions")}
          <Switch checked={mentions.value} onCheckedChange={mentions.setValue} />
        </Label>
      </SettingsRow>
      <SettingsRow
        title={t("response_labels")}
        description={t("show_answering_assistant_name_next_to_response")}
      >
        <Label className="flex items-center justify-between gap-2 py-1 font-normal">
          {t("show_labels")}
          <Switch checked={labels.value} onCheckedChange={labels.setValue} />
        </Label>
      </SettingsRow>
    </SettingsGroup>
  );
}

function PublishingSection({ groupChat }: { groupChat: GroupChat }) {
  const t = useTranslations();
  const { routeId } = useSpace();
  const queryClient = useQueryClient();
  const [showDialog, setShowDialog] = useState(false);

  const permissions = groupChat.permissions ?? [];
  const canPublish = permissions.includes("publish");
  const canToggleInsights = permissions.includes("insight_toggle");

  const publish = useMutation({
    mutationFn: () =>
      unwrap(
        browserApi.POST("/api/v1/group-chats/{id}/publish/", {
          params: { path: { id: groupChat.id }, query: { published: !groupChat.published } }
        })
      ),
    onSuccess: (updated) => {
      queryClient.setQueryData(["group-chats", groupChat.id], updated);
      void queryClient.invalidateQueries({ queryKey: ["spaces", routeId] });
      setShowDialog(false);
    },
    onError: (error) => toastApiError(error, t)
  });

  const insights = useEditorField({
    key: "insights",
    value: groupChat.insight_enabled,
    patch: (insight_enabled) => ({ insight_enabled }),
    problem: () => (canToggleInsights ? undefined : t("only_space_admins_toggle"))
  });
  if (!canPublish && !canToggleInsights) return null;

  return (
    <SettingsGroup title={t("publishing")}>
      {canPublish && (
        <SettingsRow title={t("status")} description={t("publishing_group_chat_description")}>
          <div className="flex items-center gap-3">
            <Badge variant={groupChat.published ? "default" : "outline"}>
              {groupChat.published ? t("published") : t("draft")}
            </Badge>
            <Button
              variant={groupChat.published ? "destructive" : "default"}
              size="sm"
              onClick={() => setShowDialog(true)}
            >
              {groupChat.published ? t("unpublish") : t("publish")}
            </Button>
          </div>
          <PublishDialog
            open={showDialog}
            onOpenChange={setShowDialog}
            name={groupChat.name}
            published={groupChat.published}
            pending={publish.isPending}
            onConfirm={() => publish.mutate()}
          />
        </SettingsRow>
      )}
      {canToggleInsights && (
        <SettingsRow
          title={t("insights")}
          description={t("collect_insights_about_group_chat_usage")}
        >
          <Label className="flex items-center justify-between gap-2 py-1 font-normal">
            {t("enable_insights")}
            <Switch
              checked={insights.value}
              disabled={!canToggleInsights}
              onCheckedChange={insights.setValue}
            />
          </Label>
        </SettingsRow>
      )}
    </SettingsGroup>
  );
}

export function GroupChatEditor({ groupChatId }: { groupChatId: string }) {
  const update = useUpdateGroupChat(groupChatId);
  return (
    <ResourceEditor key={groupChatId} save={update.mutateAsync}>
      <GroupChatEditorContent groupChatId={groupChatId} />
    </ResourceEditor>
  );
}

function GroupChatEditorContent({ groupChatId }: { groupChatId: string }) {
  const t = useTranslations();
  const { routeId } = useSpace();
  const { data: groupChat } = useSuspenseQuery(groupChatQueryOptions(browserApi, groupChatId));
  const changes = useEditorChanges();
  const members = changes.tools?.assistants ?? groupChat.tools.assistants;
  const created = useJustCreated("group-chat", groupChatId);
  useCreatedAnnouncement(created, t("group_chat_created_announcement"));
  const permissions = groupChat.permissions ?? [];
  const summary = editorSummaries(t);
  const sections: SettingsSection[] = [
    {
      id: "general",
      label: t("general"),
      icon: SlidersHorizontal,
      node: <GeneralSection groupChat={groupChat} focusName={created} />
    },
    {
      id: "assistants",
      label: t("assistants"),
      icon: Bot,
      summary:
        members.length > 0
          ? t("space_assistants_count", { count: members.length })
          : t("editor_summary_no_assistants"),
      node: <AssistantsSection groupChat={groupChat} />
    },
    {
      id: "advanced",
      label: t("advanced_settings"),
      icon: Wrench,
      node: <AdvancedSection groupChat={groupChat} />
    },
    ...(permissions.includes("publish") || permissions.includes("insight_toggle")
      ? [
          {
            id: "publishing",
            label: t("publishing"),
            icon: Send,
            summary: summary.publishing(groupChat.published),
            node: <PublishingSection groupChat={groupChat} />
          }
        ]
      : [])
  ];

  const test = (
    <Button asChild size="sm">
      <Link href={chatPartnerHref(routeId, { type: "group-chat", id: groupChat.id })}>
        <Play className="size-4" />
        {t("test")}
      </Link>
    </Button>
  );
  const phone = useEditorPhoneIndex({
    section: "assistants",
    name: groupChat.name,
    actions: (
      <AstryxButton
        href={chatPartnerHref(routeId, { type: "group-chat", id: groupChat.id })}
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
      header={<EditorHeader section="assistants" name={groupChat.name} actions={test} />}
      notice={<GroupChatDeprecationBanner />}
    />
  );
}
