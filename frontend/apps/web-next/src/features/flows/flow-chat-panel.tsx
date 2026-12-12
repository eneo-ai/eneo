import { Button } from "@astryxdesign/core/Button";
import {
  DropdownMenu,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem
} from "@astryxdesign/core/DropdownMenu";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { Heading, Text } from "@astryxdesign/core/Text";
import {
  hashKey,
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient
} from "@tanstack/react-query";
import { MessageSquare, Pencil } from "lucide-react";
import { useTranslations } from "use-intl";
import { useEffect, useMemo, useState } from "react";
import { flushSync } from "react-dom";
import { useAppContext } from "@/components/providers/app-context";
import { Banner } from "@astryxdesign/core/Banner";
import { LoadingState } from "@/components/composites/loading-state";
import { ListError } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, getErrorMessageForCode, unwrap } from "@/lib/api/errors";
import { mapSessionMessages } from "@/lib/chat/map-session";
import type { ChatPartner } from "@/lib/chat/types";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { ChatView, type ActivityState } from "@/features/chat/chat-view";
import { partnerCompletionModel } from "@/features/chat/partner-model";
import { useSpace } from "@/features/spaces/use-space";
import { useSpaceDisplayName } from "@/features/spaces/space-display-name";
import type { ComposerInsert } from "@/features/chat/chat-references";
import { flowChangeCardFor } from "./chat/flow-change-card";
import { flowRunCardFor } from "./chat/flow-run-card";
import { isFlowsToolCall } from "./chat/flows-tool-call";
import { useFlowChatReferences } from "./chat/use-flow-chat-references";
import { FlowChatSettings, NewConversationButton, OptimizeFlowButton } from "./flow-chat-controls";
import {
  authoringChatQueryOptions,
  chatWriteScope,
  flowKeys,
  confirmAuthoringMode,
  refusalCode,
  storeAuthoringChat,
  type FlowAuthoringChat,
  type FlowPublic
} from "./flows-api";
import { flowErrorText } from "./runs/run-messages";

type ChatPanelProps = {
  flow: FlowPublic;
  /** A tool of the chat finished, or an answer ended: the flow may have changed. */
  onFlowMayHaveChanged: () => void;
  /** A refused mode change, shown with the page's other refusals. */
  onRefused: (error: unknown, title: string) => void;
  /**
   * The chat's composer while it is on screen, or null: the page's
   * FlowReferences (the one reference card of the page, for the chat and
   * the definition alike) and "Fråga assistenten" put things into it.
   */
  onComposer: (composer: ComposerInsert | null) => void;
  onWorkChange?: (active: boolean) => void;
  /**
   * Puts a prepared request ("Optimera flödet") into the composer at the
   * caret, never sending it nor changing the mode; absent until the
   * composer is on the page.
   */
  onAskChat?: (text: string) => void;
};

type ChatMode = {
  draftKey?: string;
  changing: boolean;
  hold?: string;
  change: (editing: boolean) => void;
  retry?: () => void;
};

/**
 * The server chooses tools from the saved mode. In particular a request to
 * leave edit mode does not turn it off until that request is acknowledged.
 */
function ModePicker({
  editing,
  published,
  sending,
  mode
}: {
  editing: boolean;
  published: boolean;
  sending: boolean;
  mode: ChatMode;
}) {
  const t = useTranslations();
  const label = editing ? t("flows_chat_mode_edit") : t("flows_chat_mode_ask");
  const locked = sending || Boolean(mode.hold);
  return (
    <DropdownMenu
      placement="above"
      // Keep the same button on a failed read and on recovery. A retry
      // is a direct action, so it must not inherit the menu handlers.
      renderTrigger={(props) =>
        mode.retry ? (
          <Button
            variant="ghost"
            size="sm"
            label={t("flows_chat_mode_retry")}
            isDisabled={sending || mode.changing}
            onClick={mode.retry}
          />
        ) : (
          <Button
            {...props}
            variant="ghost"
            size="sm"
            label={mode.changing ? t("flows_chat_mode_changing") : label}
            isDisabled={locked}
            aria-label={
              mode.changing
                ? t("flows_chat_mode_changing")
                : t("flows_chat_mode_current", { mode: label })
            }
            icon={
              editing ? (
                <Pencil aria-hidden="true" className="size-4" />
              ) : (
                <MessageSquare aria-hidden="true" className="size-4" />
              )
            }
            className={cn(
              "rounded-ax-element h-8 px-2 text-[13px] font-semibold pointer-coarse:h-11",
              editing ? "text-ax-warning" : "text-ax-text-secondary hover:text-ax-text"
            )}
          />
        )
      }
    >
      <DropdownMenuRadioGroup
        label={t("flows_chat_mode")}
        value={editing ? "edit" : "ask"}
        onChange={(value) => {
          if (!locked) mode.change(value === "edit");
        }}
      >
        <DropdownMenuRadioItem
          value="ask"
          label={t("flows_chat_mode_ask")}
          description={t("flows_chat_mode_ask_description")}
          icon={<MessageSquare aria-hidden="true" />}
        />
        <DropdownMenuRadioItem
          value="edit"
          label={t("flows_chat_mode_edit")}
          description={
            published ? t("flows_chat_mode_edit_published") : t("flows_chat_mode_edit_description")
          }
          isDisabled={published}
          icon={<Pencil aria-hidden="true" />}
        />
      </DropdownMenuRadioGroup>
    </DropdownMenu>
  );
}

/** The conversation itself, once the chat, its assistant and its history are loaded. */
function AuthoringConversation({
  flow,
  chat,
  onFlowMayHaveChanged,
  mode,
  onComposer,
  onWorkChange,
  onAskChat
}: Pick<ChatPanelProps, "onComposer" | "onAskChat" | "onWorkChange"> & {
  flow: FlowPublic;
  chat: FlowAuthoringChat;
  onFlowMayHaveChanged: () => void;
  mode: ChatMode;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const published = flow.published_version != null;
  const { references, composer } = useFlowChatReferences(flow);
  // The page's references (pills, the card, "Fråga assistenten") reach the composer through it.
  useEffect(() => {
    onComposer(composer);
  }, [composer, onComposer]);
  useEffect(() => () => onComposer(null), [onComposer]);
  const { space, routeId } = useSpace();
  const spaceName = useSpaceDisplayName();
  const { tenant, user } = useAppContext();
  const [activity, setActivity] = useState<ActivityState | null>(null);
  // The conversation shown first; a later one was started here ("Ny
  // konversation"), and its composer takes the focus the dialog left behind.
  const [firstSession] = useState(chat.session_id);

  const assistant = useQuery({
    queryKey: ["assistants", chat.assistant_id],
    queryFn: ({ signal }) =>
      unwrap(
        browserApi.GET("/api/v1/assistants/{id}/", {
          params: { path: { id: chat.assistant_id } },
          signal
        })
      )
  });
  // Read once per visit: the view owns the messages from then on.
  const conversation = useQuery({
    queryKey: ["conversations", "detail", chat.session_id],
    queryFn: ({ signal }) =>
      unwrap(
        browserApi.GET("/api/v1/conversations/{session_id}/", {
          params: { path: { session_id: chat.session_id } },
          signal
        })
      ),
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    retry: false
  });
  const initialMessages = useMemo(
    () => (conversation.data ? mapSessionMessages(conversation.data.messages) : []),
    [conversation.data]
  );

  const failed = [assistant, conversation].find((query) => query.isError);
  const fallback = failed ? (
    <div className="p-4">
      <ListError error={failed.error} onRetry={() => void failed.refetch()} />
    </div>
  ) : (
    <LoadingState label={t("flows_chat_loading")} rows={3} className="p-4" />
  );
  if (!assistant.data || assistant.isError) return fallback;

  const model = assistant.data;
  const confirming = mode.changing || Boolean(mode.retry);
  const editing = chat.editing && !published;
  // The chat's assistant is hidden and named after the flow; the panel names
  // it by what it does. A published flow has no draft to change (the panel's
  // header says why); in Fråga the chat changes nothing either.
  const partner: ChatPartner = {
    type: "assistant",
    id: model.id,
    name: t("flows_chat_partner_name"),
    description: published
      ? t("flows_chat_partner_description_published")
      : confirming
        ? t("flows_chat_mode_explanation")
        : editing
          ? t("flows_chat_partner_description")
          : t("flows_chat_partner_description_ask"),
    allowedAttachments: model.allowed_attachments,
    insightEnabled: false,
    iconId: null,
    knowledge: [],
    spaceName,
    // The personal chat's lists ("Fortsätt", "Dina assistenter") are other
    // conversations, not this flow's: the flow chat never shows them.
    personalSpace: false,
    securityClassification: space.security_classification?.name ?? null,
    mcpServers: model.mcp_servers ?? [],
    enabledCapabilities: model.enabled_capabilities,
    availableCapabilities: model.available_capabilities,
    effectiveConfig: model.effective_config ?? null,
    completionModel: partnerCompletionModel(model, space.completion_models)
  };

  return (
    <ChatView
      key={`${tenant.id}:${user.id}:${flow.id}:${model.id}:${mode.draftKey ?? chat.session_id}`}
      conversation={{
        key: chat.session_id,
        fallback: !conversation.data || conversation.isError ? fallback : undefined
      }}
      focusComposerIfLost={chat.session_id !== firstSession}
      partner={partner}
      initialSessionId={chat.session_id}
      initialMessages={initialMessages}
      activity={activity}
      onActivityChange={setActivity}
      onWorkChange={onWorkChange}
      // Beside the flow's definition: the activity stays over the chat.
      inColumn
      startHeadingLevel={3}
      references={references}
      // A run the chat starts shows in the answer, with its progress and
      // result; a change shows the steps it touched, each field before and after.
      toolCards={(call) =>
        flowRunCardFor(call, flow, routeId, onAskChat) ?? flowChangeCardFor(call)
      }
      footerActions={(sending) => (
        <ModePicker editing={editing} published={published} sending={sending} mode={mode} />
      )}
      sendUnavailable={mode.hold}
      placeholder={
        confirming
          ? t("flows_chat_message")
          : editing
            ? t("flows_chat_placeholder_edit")
            : t("flows_chat_placeholder_ask")
      }
      // Named by what a message does in the mode it is sent in.
      composerLabel={
        confirming
          ? t("flows_chat_message")
          : editing
            ? t("flows_chat_composer_label_edit")
            : undefined
      }
      onToolCallFinished={(call) => {
        if (isFlowsToolCall(call)) onFlowMayHaveChanged();
      }}
      onAnswerFinished={() => {
        onFlowMayHaveChanged();
        // The turn's start may have left edit mode after a pause: show the mode the server holds.
        void queryClient.invalidateQueries({ queryKey: flowKeys.authoringChat(flow.id) });
      }}
    />
  );
}

/**
 * Follow the panel that is on screen when the reply arrives. The panel which
 * started a switch may have unmounted (a round trip to the flow list).
 */
function useChatSession(flowId: string, published: boolean, sessionId?: string) {
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const [continuation, setContinuation] = useState<{
    from: string;
    session: string;
    draft: string;
  }>();
  useEffect(() => {
    const key = flowKeys.authoringChat(flowId);
    const hash = hashKey(key);
    let shown = queryClient.getQueryData<FlowAuthoringChat>(key);
    return queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== "updated" || event.query.queryHash !== hash) return;
      if (event.action.type !== "success") return;
      const previous = shown;
      shown = event.action.data as FlowAuthoringChat | undefined;
      if (!previous || !shown) return;

      const switching = queryClient.isMutating({ mutationKey: key }) > 0;
      if (previous.session_id === shown.session_id) {
        if (
          !published &&
          !switching &&
          !event.action.manual &&
          previous.editing &&
          !shown.editing
        ) {
          announce(t("flows_chat_mode_ask_after_pause"));
        }
        return;
      }

      // Only a direct mode write can carry a draft. A read might reflect
      // another tab's session. A deliberate reset starts with an empty box.
      if (!event.action.manual) {
        toast.warning(t("flows_chat_conversation_changed"));
      } else if (
        switching &&
        shown.editing &&
        !queryClient.isMutating({ mutationKey: flowKeys.chatSettings(flowId) })
      ) {
        const session = shown.session_id;
        const from = previous.session_id;
        // Update the draft identity before the new conversation is rendered.
        flushSync(() =>
          setContinuation((last) => ({
            from,
            session,
            draft: last?.session === from ? last.draft : from
          }))
        );
      }
    });
  }, [announce, flowId, published, queryClient, t]);
  return continuation && (continuation.session === sessionId || continuation.from === sessionId)
    ? continuation.draft
    : sessionId;
}

function useChatMode(
  flow: FlowPublic,
  current: FlowAuthoringChat | undefined,
  unconfirmed: boolean,
  onRefused: ChatPanelProps["onRefused"]
): ChatMode {
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  // Leaving the flow and coming back must not clear an in-flight switch.
  const key = flowKeys.authoringChat(flow.id);
  const changing = useIsMutating({ mutationKey: key }) > 0;
  const savingSettings = useIsMutating({ mutationKey: flowKeys.chatSettings(flow.id) }) > 0;
  const draftKey = useChatSession(flow.id, flow.published_version != null, current?.session_id);
  const mode = useMutation({
    mutationKey: key,
    scope: chatWriteScope(flow.id),
    mutationFn: ({
      chat,
      change
    }: {
      chat: FlowAuthoringChat;
      change?: { editing: boolean; expectedRevision: number };
    }) => confirmAuthoringMode(queryClient, chat, change),
    onSuccess: async ({ updated, acknowledged }, { chat }) => {
      if (acknowledged) await storeAuthoringChat(queryClient, updated);
      else if (updated.session_id !== chat.session_id) return;
      announce(
        updated.editing && updated.session_id !== chat.session_id
          ? t("flows_chat_new_conversation_after_pause")
          : updated.editing
            ? t("flows_chat_editing_on")
            : t("flows_chat_editing_off")
      );
    },
    onError: (error, { change }) => {
      const unknown = queryClient.getQueryState(key)?.status === "error";
      if (unknown) announce(t("flows_chat_mode_unknown"));
      if (change && (!unknown || refusalCode(error))) {
        onRefused(error, t("flows_notice_mode_not_changed"));
      }
    }
  });

  const hold = unconfirmed
    ? t("flows_chat_mode_unknown")
    : changing
      ? t("flows_chat_mode_wait")
      : savingSettings
        ? t("flows_chat_settings_wait")
        : undefined;
  return {
    draftKey,
    changing,
    hold,
    change: (editing) => {
      if (!current || hold || editing === current.editing || flow.published_version != null) return;
      mode.mutate({ chat: current, change: { editing, expectedRevision: flow.draft_revision } });
    },
    retry: unconfirmed && current ? () => mode.mutate({ chat: current }) : undefined
  };
}

type Unavailable = { status: "info" | "warning"; text: string };

/**
 * Why the chat cannot be opened: no edit access, no model with tools, or a
 * model whose limits nobody declared, which an administrator can put right.
 * Always in the catalog's words: the core's own message is English.
 */
function unavailableReason(
  error: unknown,
  t: ReturnType<typeof useTranslations>
): Unavailable | null {
  if (!(error instanceof EneoApiError)) return null;
  if (error.status === 403) return { status: "info", text: t("flows_chat_no_access") };
  if (error.status !== 400) return null;
  if (error.reason === "unknown_model_capacity") {
    return { status: "warning", text: t("flows_chat_model_capacity_unknown") };
  }
  if (error.reason === "flow_authoring_chat_no_model") {
    return { status: "info", text: t("flows_chat_no_model") };
  }
  return {
    status: "info",
    text:
      flowErrorText(error.reason, t) ?? getErrorMessageForCode(error.code, t) ?? t("request_failed")
  };
}

/**
 * The flow's chat: an ordinary conversation with an assistant whose tools
 * reach only this flow. It opens in view mode; the switch above it lets the
 * chat change the draft, and the page shows each change as the chat's tools
 * make it.
 */
export function FlowChatPanel({
  flow,
  onFlowMayHaveChanged,
  onRefused,
  onComposer,
  onWorkChange,
  onAskChat
}: ChatPanelProps) {
  const t = useTranslations();
  // The chat needs edit access; without it the core would refuse it (a 403
  // still says so, should the flag be out of date).
  const mayEdit = flow.permissions.can_edit;
  const queryClient = useQueryClient();
  const chat = useQuery({
    ...authoringChatQueryOptions(flow.id),
    enabled: mayEdit,
    // A focus read must not publish the new session ahead of the mode response.
    refetchOnWindowFocus: () =>
      queryClient.isMutating({ mutationKey: flowKeys.authoringChat(flow.id) }) ? false : "always"
  });
  const mode = useChatMode(flow, chat.data, chat.isRefetchError, onRefused);
  const lockSettings = Boolean(mode.hold);
  const unavailable: Unavailable | null = !mayEdit
    ? { status: "info", text: t("flows_chat_no_access") }
    : chat.isError
      ? unavailableReason(chat.error, t)
      : null;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="border-ax-border flex flex-col gap-0.5 border-b px-4 py-3">
        {/* The panel is narrow: the actions sit in the title row as icon
            buttons, and the chat's settings are behind one of them. */}
        <div className="flex items-center justify-between gap-2">
          <Heading level={2} weight="semibold" className="min-w-0 truncate text-lg">
            {t("flows_chat_heading")}
          </Heading>
          {chat.data ? (
            <span className="-my-1 -me-2 flex shrink-0 items-center gap-0.5">
              {onAskChat && flow.steps.length > 0 ? (
                <OptimizeFlowButton onAskChat={onAskChat} />
              ) : null}
              <NewConversationButton
                chat={chat.data}
                disabled={lockSettings}
                onRefused={onRefused}
              />
              <FlowChatSettings chat={chat.data} disabled={lockSettings} onRefused={onRefused} />
            </span>
          ) : null}
        </div>
        {flow.published_version != null ? (
          <Text type="supporting" size="sm" as="p" display="block" className="m-0">
            {t("flows_chat_published_intro")}
          </Text>
        ) : null}
      </div>
      {chat.data ? (
        <AuthoringConversation
          flow={flow}
          chat={chat.data}
          onFlowMayHaveChanged={onFlowMayHaveChanged}
          mode={mode}
          onComposer={onComposer}
          onWorkChange={onWorkChange}
          onAskChat={onAskChat}
        />
      ) : mayEdit && !chat.isError ? (
        <LoadingState label={t("flows_chat_loading")} rows={3} className="p-4" />
      ) : (
        <div className="p-4">
          {unavailable ? (
            <Banner
              status={unavailable.status}
              title={t("flows_chat_unavailable")}
              description={unavailable.text}
              collapsible={false}
            />
          ) : (
            <ListError
              error={chat.error}
              title={t("flows_chat_failed")}
              onRetry={() => void chat.refetch()}
            />
          )}
        </div>
      )}
    </div>
  );
}
