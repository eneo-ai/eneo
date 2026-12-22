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
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useAppContext } from "@/components/providers/app-context";
import { Banner } from "@astryxdesign/core/Banner";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { LoadingState } from "@/components/composites/loading-state";
import { ListError } from "@/components/composites/query-state";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, getErrorMessageForCode, unwrap } from "@/lib/api/errors";
import { retryTransientFailure } from "@/lib/api/query";
import { mapSessionMessages } from "@/lib/chat/map-session";
import type { ChatPartner } from "@/lib/chat/types";
import { useFocusRescue } from "@/lib/focus-rescue";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { PublicationCheck } from "@/features/chat/tool-approvals";
import { ChatView, type ActivityState } from "@/features/chat/chat-view";
import { partnerCompletionModel } from "@/features/chat/partner-model";
import { spaceQueryOptions } from "@/features/spaces/space";
import { useSpace } from "@/features/spaces/use-space";
import { useSpaceDisplayName } from "@/features/spaces/space-display-name";
import type { ComposerInsert } from "@/features/chat/chat-references";
import { flowChangeCardFor } from "./chat/flow-change-card";
import { flowRunCardFor } from "./chat/flow-run-card";
import { shouldRefreshFlowAfterTool } from "./chat/flows-tool-call";
import { SketchInstructions, hasSketchRequest } from "./chat/sketch-request";
import { useFlowChatReferences } from "./chat/use-flow-chat-references";
import {
  FlowChatSettings,
  NewConversationButton,
  OptimizeFlowButton,
  chatResetKey,
  flowChatModelId,
  flowChatModels
} from "./flow-chat-controls";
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

type RetryRead = { run: () => void; busy: boolean };

type ChatPanelProps = {
  checkPublication?: PublicationCheck;
  flow: FlowPublic;
  /** A failed background read left the last known publication on screen. */
  flowRetry?: RetryRead;
  onFlowMayHaveChanged: () => void;
  /** A refused mode change, shown with the page's other refusals. */
  onRefused: (error: unknown, title: string) => void;
  /** Expose the mounted composer to step references and prepared questions. */
  onComposer: (composer: ComposerInsert | null) => void;
  onWorkChange?: (active: boolean) => void;
  /** Append to the draft without sending or switching modes. */
  onAskChat?: (text: string) => void;
};

type ChatMode = {
  draftKey?: string;
  onDraftChange: (hasInput: boolean) => void;
  recovery?: { from: string; choose: (keep: boolean) => void };
  changing: boolean;
  savingSettings: boolean;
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
  hasAnswerDraft,
  draft,
  mode,
  retryRead
}: {
  editing: boolean;
  hasAnswerDraft: boolean;
  draft: string;
  published: boolean;
  sending: boolean;
  mode: ChatMode;
  retryRead?: RetryRead & { label: string };
}) {
  const t = useTranslations();
  const label = editing ? t("flows_chat_mode_edit") : t("flows_chat_mode_ask");
  const locked = sending || Boolean(mode.hold);
  const request = t("flows_chat_sketch_request");
  const hasSketch = hasSketchRequest(draft);
  const [confirmSwitch, setConfirmSwitch] = useState(false);
  const retry =
    retryRead ??
    (mode.retry && { run: mode.retry, busy: mode.changing, label: t("flows_chat_mode_retry") });
  return (
    <>
      <DropdownMenu
        placement="above"
        // Keep the same button on a failed read and on recovery. A retry
        // is a direct action, so it must not inherit the menu handlers.
        renderTrigger={(props) =>
          retry ? (
            <Button
              variant="ghost"
              size="sm"
              label={retry.label}
              isDisabled={sending}
              isLoading={retry.busy}
              isInterruptible
              onClick={() => {
                if (!retry.busy) retry.run();
              }}
            >
              {/* Reduced motion skips the delayed fade that clears the label under the spinner. */}
              <span className={retry.busy ? "motion-reduce:invisible" : undefined}>
                {retry.label}
              </span>
            </Button>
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
            if (locked) return;
            const enterEdit = value === "edit";
            if (enterEdit && hasSketch) return;
            if (enterEdit && !editing && hasAnswerDraft) setConfirmSwitch(true);
            else mode.change(enterEdit);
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
              published
                ? t("flows_chat_mode_edit_published")
                : hasSketch
                  ? t("flows_chat_sketch_remove")
                  : t("flows_chat_mode_edit_description")
            }
            isDisabled={published || hasSketch}
            icon={<Pencil aria-hidden="true" />}
          />
        </DropdownMenuRadioGroup>
      </DropdownMenu>
      {hasSketch && !editing && !retry && (
        <SketchInstructions request={draft.includes(request) ? request : ""} />
      )}
      <ConfirmDialogControlled
        open={confirmSwitch}
        onOpenChange={setConfirmSwitch}
        title={t("flows_chat_switch_title")}
        description={t("flows_chat_switch_risk")}
        cancelLabel={t("flows_chat_keep_answering")}
        confirmLabel={
          locked || published || editing || hasSketch ? null : t("flows_chat_switch_confirm")
        }
        variant="default"
        onConfirm={() => {
          setConfirmSwitch(false);
          mode.change(true);
        }}
      />
    </>
  );
}

function RecoverDraft({ choose }: { choose: (keep: boolean) => void }) {
  const t = useTranslations();
  const keep = useRef<HTMLButtonElement>(null);
  const rescue = useFocusRescue();
  useEffect(() => {
    rescue(() => keep.current);
  }, [rescue]);

  return (
    <div className="min-h-0 overflow-y-auto p-4">
      <Banner
        role="alert"
        status="warning"
        title={t("flows_chat_recover_title")}
        description={t("flows_chat_recover_description")}
        collapsible={false}
      />
      <div className="mt-3 flex flex-wrap gap-2">
        <Button ref={keep} label={t("flows_chat_recover_keep")} onClick={() => choose(true)} />
        <Button
          variant="ghost"
          label={t("flows_chat_recover_discard")}
          onClick={() => choose(false)}
        />
      </div>
    </div>
  );
}

/** The conversation itself, once the chat, its assistant and its history are loaded. */
function AuthoringConversation({
  flow,
  flowRetry,
  chat,
  onFlowMayHaveChanged,
  mode,
  onComposer,
  onWorkChange,
  checkPublication,
  onAskChat
}: Pick<
  ChatPanelProps,
  "checkPublication" | "flowRetry" | "onComposer" | "onAskChat" | "onWorkChange"
> & {
  flow: FlowPublic;
  chat: FlowAuthoringChat;
  onFlowMayHaveChanged: () => void;
  mode: ChatMode;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const published = flow.published_version != null;
  const editing = chat.editing && !published;
  const { space, routeId } = useSpace();
  const spaceName = useSpaceDisplayName();
  const { tenant, user } = useAppContext();
  const [activity, setActivity] = useState<ActivityState | null>(null);
  // The conversation shown first; a later one was started here ("Ny
  // konversation"), and its composer takes the focus the dialog left behind.
  const [firstSession] = useState(chat.session_id);

  const assistantKey = ["assistants", chat.assistant_id] as const;
  const assistant = useQuery({
    queryKey: assistantKey,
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

  const { references, composer, sketchCardFor } = useFlowChatReferences(
    flow,
    !editing && !mode.changing && !mode.retry && !mode.hold && !flowRetry
  );
  // The page's references (pills, the card, "Fråga assistenten") reach the composer through it.
  useEffect(() => {
    onComposer(composer);
  }, [composer, onComposer]);
  useEffect(() => () => onComposer(null), [onComposer]);

  const failed = [assistant, conversation].find((query) => query.isError);
  const fallback = failed ? (
    <div className="p-4">
      <ListError error={failed.error} onRetry={() => void failed.refetch()} />
    </div>
  ) : (
    <LoadingState label={t("flows_chat_loading")} rows={3} className="p-4" />
  );
  // A settings change refreshes this assistant. A network failure must
  // not unmount the answer card. Never keep it on an access refusal.
  const refreshFailed = assistant.isRefetchError && retryTransientFailure(0, assistant.error);
  if (!assistant.data || (assistant.isError && !refreshFailed)) return fallback;

  const retryRead = flowRetry
    ? { ...flowRetry, label: t("flows_chat_flow_retry"), reason: t("flows_chat_flow_failed") }
    : refreshFailed
      ? {
          run: () => void assistant.refetch(),
          busy: assistant.isFetching,
          label: t("flows_chat_refresh_retry"),
          reason: t("flows_chat_refresh_failed")
        }
      : undefined;
  const model = assistant.data;
  const confirming = mode.changing || Boolean(mode.retry);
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

  // A file can finish uploading in the same tick as a query or mutation
  // changes. Compare the original intent with the cache before dispatch,
  // without a network round trip or waiting for the next render.
  function sessionChanged() {
    const key = flowKeys.authoringChat(flow.id);
    const latest = queryClient.getQueryState<FlowAuthoringChat>(key);
    // Another tab can change the model in place without replacing the assistant.
    const latestSpace = queryClient.getQueryData(spaceQueryOptions(browserApi, routeId).queryKey);
    // Unpublishing can reactivate a saved Edit preference.
    const definition = queryClient.getQueryState<FlowPublic>(flowKeys.flow(flow.id));
    if (
      definition?.status !== "success" ||
      (definition.fetchStatus !== "idle" && definition.fetchFailureCount > 0) ||
      !definition.data?.permissions.can_edit ||
      definition.data.published_version !== flow.published_version ||
      latest?.status !== "success" ||
      latest.data?.flow_id !== flow.id ||
      latest.data.session_id !== chat.session_id ||
      latest.data?.assistant_id !== chat.assistant_id ||
      latest.data?.editing !== chat.editing ||
      latest.data.completion_model_id !== chat.completion_model_id ||
      latest.data.reasoning_effort !== chat.reasoning_effort ||
      !latestSpace ||
      flowChatModelId(latest.data, flowChatModels(latestSpace.completion_models)) !==
        flowChatModelId(chat, flowChatModels(space.completion_models)) ||
      queryClient.getQueryState(assistantKey)?.status !== "success" ||
      queryClient.isMutating({ mutationKey: flowKeys.publication(flow.id) }) ||
      queryClient.isMutating({ mutationKey: key }) ||
      queryClient.isMutating({ mutationKey: flowKeys.chatSettings(flow.id) })
    ) {
      return true;
    }
    return false;
  }

  function recheckSend(question: string) {
    if (editing && hasSketchRequest(question)) return t("flows_chat_sketch_send_in_ask");
    if (sessionChanged()) return t("flows_chat_send_interrupted");
  }

  return (
    <ChatView
      key={`${tenant.id}:${user.id}:${flow.id}:${model.id}:${mode.draftKey ?? chat.session_id}`}
      conversation={{
        key: chat.session_id,
        // Steps and runs have their own addresses on the same flow page.
        preserveOnSearchChange: true,
        // A reset may still confirm this session. Avoid announcing a
        // recovery choice behind the confirmation dialog.
        fallback:
          mode.recovery && !mode.savingSettings ? (
            <RecoverDraft choose={mode.recovery.choose} />
          ) : mode.recovery || !conversation.data || conversation.isError ? (
            fallback
          ) : undefined
      }}
      focusComposerIfLost={chat.session_id !== firstSession}
      partner={partner}
      initialSessionId={mode.recovery?.from ?? chat.session_id}
      onDraftChange={mode.onDraftChange}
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
        sketchCardFor(call) ??
        flowRunCardFor(call, flow, routeId, onAskChat) ??
        flowChangeCardFor(call)
      }
      footerActions={(sending, hasAnswerDraft, draft) => (
        <ModePicker
          editing={editing}
          published={published}
          sending={sending}
          hasAnswerDraft={hasAnswerDraft}
          draft={draft}
          mode={mode}
          retryRead={retryRead}
        />
      )}
      sendUnavailable={retryRead?.reason ?? mode.hold}
      flowDraftEditingAllowed={editing}
      recheckSend={recheckSend}
      checkPublication={(revision) => {
        // A publication from the header also changes the editing session.
        // Explain an existing hold before treating that change as an unknown draft.
        const hold = checkPublication?.(revision);
        if (hold) return hold;
        if (!checkPublication || !editing || sessionChanged())
          return { message: t("flows_publish_unavailable") };
      }}
      answerContext={{
        hint: t(editing ? "flows_chat_answer_edit" : "flows_chat_answer_ask"),
        // A recheck can return a different session after a lost response.
        readOnly: mode.changing && (!editing || Boolean(mode.retry))
      }}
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
        if (shouldRefreshFlowAfterTool(call, flow)) onFlowMayHaveChanged();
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
  const hasDraft = useRef(false);
  const onDraftChange = useCallback((active: boolean) => {
    hasDraft.current = active;
  }, []);
  const [continuation, setContinuation] = useState<{
    from: string;
    session: string;
    draft: string;
    pendingFrom?: string;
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

      const session = shown.session_id;
      const switching = queryClient.isMutating({ mutationKey: key }) > 0;
      const reset =
        event.action.manual &&
        queryClient.isMutating({
          mutationKey: chatResetKey(flowId),
          predicate: (mutation) => !mutation.state.isPaused
        }) > 0;
      if (reset) {
        // A focus read can discover the committed reset before its reply.
        // Only that reply may dismiss the choice for this session.
        setContinuation((last) => (last?.session === session ? undefined : last));
        return;
      }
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

      // A recovery read might reflect another tab's session. Keep the
      // upload owner and the old text scope until the author chooses.
      const confirmedSwitch =
        event.action.manual &&
        switching &&
        shown.editing &&
        !queryClient.isMutating({ mutationKey: flowKeys.chatSettings(flowId) });
      const from = previous.session_id;
      // Even a settings reply can report a session the author did not choose.
      const pending = !confirmedSwitch && hasDraft.current;
      if (previous.assistant_id === shown.assistant_id && (pending || confirmedSwitch)) {
        // Update the draft identity before the new conversation is rendered.
        flushSync(() =>
          setContinuation((last) => ({
            from,
            session,
            draft: last?.session === from ? last.draft : from,
            pendingFrom: pending ? (last?.pendingFrom ?? from) : undefined
          }))
        );
      } else if (!event.action.manual) {
        toast.warning(t("flows_chat_conversation_changed"));
      }
    });
  }, [announce, flowId, published, queryClient, t]);
  const active =
    continuation && (continuation.session === sessionId || continuation.from === sessionId)
      ? continuation
      : undefined;
  return {
    onDraftChange,
    draftKey: active?.draft ?? sessionId,
    recovery: active?.pendingFrom
      ? {
          from: active.pendingFrom,
          choose: (keep: boolean) => {
            // A second read may already have replaced the offered session.
            setContinuation((last) =>
              last !== active ? last : keep ? { ...active, pendingFrom: undefined } : undefined
            );
          }
        }
      : undefined
  };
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
  const session = useChatSession(flow.id, flow.published_version != null, current?.session_id);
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
    ...session,
    changing,
    savingSettings,
    hold,
    change: (editing) => {
      if (!current || hold || editing === current.editing || flow.published_version != null) return;
      mode.mutate({ chat: current, change: { editing, expectedRevision: flow.draft_revision } });
    },
    retry: unconfirmed && current ? () => mode.mutate({ chat: current }) : undefined
  };
}

type Unavailable = { status: "info" | "warning"; text: string };

function chatForbidden(error: unknown) {
  return error instanceof EneoApiError && error.status === 403;
}

/**
 * Why the chat cannot be opened: no model with tools, or a
 * model whose limits nobody declared, which an administrator can put right.
 * Always in the catalog's words: the core's own message is English.
 */
function unavailableReason(
  error: unknown,
  t: ReturnType<typeof useTranslations>
): Unavailable | null {
  if (!(error instanceof EneoApiError)) return null;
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
  flowRetry,
  onFlowMayHaveChanged,
  onRefused,
  onComposer,
  onWorkChange,
  checkPublication,
  onAskChat
}: ChatPanelProps) {
  const t = useTranslations();
  // The chat needs edit access; without it the core would refuse it (a 403
  // still says so, should the flag be out of date).
  const mayEdit = flow.permissions.can_edit;
  const queryClient = useQueryClient();
  const chat = useQuery({
    ...authoringChatQueryOptions(flow.id),
    // A failed mode check needs an explicit retry. Even returning to
    // this tab must not replace the conversation before the draft is safe.
    enabled: (query) =>
      mayEdit &&
      !chatForbidden(query.state.error) &&
      !(query.state.status === "error" && query.state.data),
    // A focus read must not publish the new session ahead of the mode response.
    refetchOnWindowFocus: () =>
      queryClient.isMutating({ mutationKey: flowKeys.authoringChat(flow.id) }) ? false : "always"
  });
  // A disabled query or a failed refetch still returns the previous chat.
  // Keep the draft for a temporary failure, but never render it after access is denied.
  const denied = !mayEdit || chatForbidden(chat.error);
  const current = denied ? undefined : chat.data;
  const mode = useChatMode(flow, current, chat.isRefetchError, onRefused);
  const lockSettings = Boolean(mode.hold || mode.recovery || flowRetry);
  const unavailable: Unavailable | null = denied
    ? { status: "info", text: t("flows_chat_no_access") }
    : chat.isError
      ? unavailableReason(chat.error, t)
      : null;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="border-ax-border phone:py-2 flex flex-col gap-0.5 border-b px-4 py-3">
        {/* The panel is narrow: the actions sit in the title row as icon
            buttons, and the chat's settings are behind one of them. */}
        <div className="flex items-center justify-between gap-2">
          <Heading level={2} weight="semibold" className="min-w-0 truncate text-lg">
            {t("flows_chat_heading")}
          </Heading>
          {current ? (
            <span className="-my-1 -me-2 flex shrink-0 items-center gap-0.5">
              {onAskChat && flow.steps.length > 0 ? (
                <OptimizeFlowButton onAskChat={onAskChat} />
              ) : null}
              <NewConversationButton chat={current} disabled={lockSettings} onRefused={onRefused} />
              <FlowChatSettings chat={current} disabled={lockSettings} onRefused={onRefused} />
            </span>
          ) : null}
        </div>
        {!denied && flow.published_version != null ? (
          <Text type="supporting" size="sm" as="p" display="block" className="m-0">
            {t("flows_chat_published_intro")}
          </Text>
        ) : null}
      </div>
      {current ? (
        <AuthoringConversation
          flow={flow}
          flowRetry={flowRetry}
          chat={current}
          onFlowMayHaveChanged={onFlowMayHaveChanged}
          mode={mode}
          onComposer={onComposer}
          checkPublication={checkPublication}
          onWorkChange={onWorkChange}
          onAskChat={onAskChat}
        />
      ) : !denied && !chat.isError ? (
        <LoadingState label={t("flows_chat_loading")} rows={3} className="p-4" />
      ) : (
        <div className="p-4">
          {unavailable ? (
            <Banner
              status={unavailable.status}
              title={t("flows_chat_unavailable")}
              description={unavailable.text}
              collapsible={false}
              endContent={
                mayEdit && denied ? (
                  <Button
                    size="sm"
                    label={t("flows_chat_check_access")}
                    onClick={() => {
                      // Discard the denied snapshot before retrying: even
                      // another failure must never bring back its messages.
                      void queryClient.resetQueries({
                        queryKey: flowKeys.authoringChat(flow.id),
                        exact: true
                      });
                    }}
                  />
                ) : undefined
              }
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
