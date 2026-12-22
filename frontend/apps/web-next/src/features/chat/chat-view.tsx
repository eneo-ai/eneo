import { useChat } from "@ai-sdk/react";
import { ChatMessageList } from "@astryxdesign/core/Chat";
import { useAnnounce, useMediaQuery, useScrollableArea } from "@astryxdesign/core/hooks";
import { Selector } from "@astryxdesign/core/Selector";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import {
  memo,
  useCallback,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ComponentProps,
  type Ref,
  type ReactNode,
  useImperativeHandle
} from "react";
import { PHONE_SCREEN_QUERY } from "@/lib/hooks/use-media-match";
import { useAppContext } from "@/components/providers/app-context";
import { browserApi } from "@/lib/api/browser";
import { useBeforeUnloadWarning } from "@/lib/hooks/use-before-unload-warning";
import { MEDIA } from "@/lib/breakpoints";
import { useOnline } from "@/lib/hooks/use-online";
import { invalidateConversationLists } from "@/lib/api/conversations";
import { describeChatFailure } from "@/lib/chat/chat-error";
import { displayPartnerName } from "@/lib/chat/partner-name";
import { createChatTransport, type ChatSendOptions } from "@/lib/chat/transport";
import type { AnswerRating, ChatPartner, EneoDataParts, EneoUIMessage } from "@/lib/chat/types";
import { deriveContextUsage, usePreflight } from "@/lib/chat/use-preflight";
import { useFocusRescue } from "@/lib/focus-rescue";
import { toast } from "@/lib/toast";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import {
  LeaveConfirmation,
  type LeaveConfirmationHandle
} from "@/components/composites/leave-confirmation";
import { useFileUploads } from "@/features/files/use-file-uploads";
import { conversationFiles, deriveActivity } from "./activity";
import { ActivityPanelBody, type ActivityTab } from "./activity-panel";
import { ActivityTimings } from "./activity-timings";
import { documentDraft } from "./side-panel/document-draft";
import { documentExport, isExportableDocument } from "./side-panel/document-export";
import { saveDocumentVersion, type DocumentSaver } from "./side-panel/document-saver";
import { conversationDocuments, editedPassage } from "./side-panel/document-versions";
import {
  addGeneratedFile,
  messageGeneratedFiles,
  messageToolCalls
} from "./side-panel/message-tool-calls";
import {
  conversationUploadGroups,
  conversationUploads,
  type PanelContents
} from "./side-panel/panel-contents";
import type { PreviewQuote } from "./side-panel/side-panel-store";
import { composeQuotedQuestion } from "./side-panel/question-quote";
import { SidePanel, type SidePanelLayout } from "./side-panel/side-panel";
import type { ToolCallRecord } from "./side-panel/message-tool-calls";
import { finishedToolCallIds, newlyFinishedToolCalls } from "./finished-tool-calls";
import { SidePanelProvider, useSidePanel } from "./side-panel/use-side-panel";
import { GroupChatDeprecationLine } from "@/features/group-chats/deprecation-notice";
import { appViewSubject, appViewTitle, messageAppViewCalls } from "@/features/mcp-apps/mcp-apps";
import { previewKindOf, type PreviewFile } from "@/features/workspace/preview/preview-kind";
import { useAnswerFeedback } from "./answer-feedback";
import { disabledCapabilitiesForRequest } from "./chat-capabilities";
import {
  ChatMessage,
  PendingAnswer,
  PendingQuestion,
  type ActivityRequest,
  type ToolCards
} from "./chat-message";
import type { ChatReferences } from "./chat-references";
import { Composer, type ComposerHandle } from "./composer";
import { ComposerDock, ConversationLayout } from "./conversation-layout";
import {
  approvalForPart,
  namesAction,
  pendingTools,
  ToolApprovalsContext,
  ToolDecisionBar,
  type PublicationCheck,
  type ToolApprovals,
  toolLabel,
  useToolApprovalState
} from "./tool-approvals";
import { ContextUsageBar, contextLimitMessage } from "./context-usage-bar";
import { ChatSkills } from "./chat-skills";
import { ChatTools, mcpConversationOptions } from "./mcp-controls";
import { QuestionPrompt, type AnswerDraft } from "./question-prompt";
import { questionToAnswer, type OpenQuestion } from "./questions";
import type { PendingUpload } from "./message-files";
import { partnerCannotAnswer } from "./partner-model";
import { awaitPartnerUpdates, hasPendingPartnerUpdates } from "./partner-updates";
import { historyQueryKey } from "./session-actions";
import { StartState, type StartHeadingLevel } from "./start-state";
import { releasePreviews, useAttachments, type Attachment } from "./use-attachments";
import { useToolChoices } from "./use-tool-choices";
import { ChatFailureNotice } from "./chat-failure-notice";
import { chatDraftOwner, useChatDraft } from "./use-chat-draft";

const NO_MENTION = "__none__";
/** The current time as ISO 8601 (the timestamp of a question sent now). */
function isoNow(): string {
  return new Date().toISOString();
}

type SentFiles = NonNullable<NonNullable<EneoUIMessage["metadata"]>["files"]>;
// The sent text cannot reconstruct which labels were picked or the exact free text.
type CardAnswer = { card: OpenQuestion; draft: AnswerDraft };

function sameQuestion(
  left: Pick<OpenQuestion, "messageId" | "toolCallId"> | null | undefined,
  right: Pick<OpenQuestion, "messageId" | "toolCallId"> | null | undefined
) {
  return (
    !!left && !!right && left.messageId === right.messageId && left.toolCallId === right.toolCallId
  );
}

/** A retry belongs to one submission, including the mode it was sent in. */
type SentQuestion = {
  text: string;
  files: SentFiles;
  tools?: ChatSendOptions["tools"];
  cardAnswer?: CardAnswer;
  flowDraftEditingAllowed?: boolean;
};

// An unsent draft can return to its card without being a submitted answer.
type RecoverableCard = { card: OpenQuestion; retry?: SentQuestion };

/** The request options of a question as they stood when it left the composer. */
type SendRequest = Omit<ChatSendOptions, "files" | "session_id" | "assistant_id" | "group_chat_id">;

/**
 * A question sent before its attachments were on the server. It waits in the
 * conversation, mirroring their progress, and the request is issued once all
 * of them are uploaded; an upload that fails, or a stop, takes it back out
 * and returns the draft to the composer.
 */
type PendingQuestionState = {
  /** The text as sent, quote included. */
  text: string;
  /** What the user typed, for the composer should the send be cancelled. */
  question: string;
  quote: PreviewQuote | null;
  /** The composer attachments it was sent with. */
  keys: string[];
  request: SendRequest;
};

/** What a question taken back before it was sent returns to the composer. */
type QuestionDraft = Pick<PendingQuestionState, "question" | "quote" | "request"> & {
  retry?: SentQuestion;
};
type ReturnTarget = "composer" | "answer" | "retry";

/**
 * Below Tailwind's `sm`, a phone: its start state docks the composer
 * (decision 5), and a waiting tool's decision takes the composer's place
 * (decision 26).
 */
const PHONE = "(width < 40rem)";

/**
 * Where the start state docks the composer from the first frame, so nothing
 * moves when the question is sent: a phone (decision 5), and a touch screen
 * from an upright iPad's width, where the thumb reaches it. Elsewhere (a
 * mouse, or a touch window from 640 to 768px) it is centred.
 */
const DOCK_START = `${PHONE}, ${MEDIA.md} and (pointer: coarse) and (hover: none)`;

/** Which answer's activity is shown, on which tab, and which source to focus. */

export type ActivityState = { messageId: string; tab: ActivityTab; source: number | null };

/**
 * Astryx's message list is an aria-live log. ACCESSIBILITY.md → AI chat: the
 * list must not be a live region (screen readers would read every streamed
 * token); the view's single polite region announces finished answers
 * instead. React never rewrites the attribute (its value never changes), so
 * turning it off once is enough.
 */
function quietLog(element: HTMLDivElement | null) {
  element?.setAttribute("aria-live", "off");
}

/**
 * A message of the conversation. Every finished answer of a saved
 * conversation can be rated on its own; the rating starts from the one stored
 * with the answer.
 */
const ConversationMessage = memo(function ConversationMessage({
  sessionId,
  onToggleActivity,
  ...props
}: Omit<ComponentProps<typeof ChatMessage>, "feedback" | "onActivityToggle"> & {
  sessionId: string | null;
  /** One handler for every message, so a finished message's props stay the same. */
  onToggleActivity: (messageId: string, trigger: HTMLElement, request?: ActivityRequest) => void;
}) {
  const { message, isStreaming } = props;
  const [rating, rate] = useAnswerFeedback(message.id, message.metadata?.feedback ?? null);
  const feedback =
    sessionId !== null && message.role === "assistant" && !isStreaming
      ? { value: rating, onChange: (value: AnswerRating) => rate(sessionId, value) }
      : null;
  return (
    <ChatMessage
      {...props}
      sessionId={sessionId}
      feedback={feedback}
      onActivityToggle={(trigger, request) => onToggleActivity(message.id, trigger, request)}
    />
  );
});

/**
 * What a file list shows of each file, as one string: a file's content (an
 * upload's transcription) never changes under its id, so it is left out.
 */
function previewFilesKey(files: readonly PreviewFile[]): string {
  return JSON.stringify(
    files.map((file) => [
      file.id,
      file.name,
      file.mimetype,
      file.size,
      file.original_size,
      file.revises_file_id,
      file.created_at
    ])
  );
}

/** Opens the latest answer's Felsökning tab; false when there is none to show yet. */
export type ChatDebugHandle = { openDebug: (trigger: HTMLElement | null) => boolean };

/** With a docked composer, the introduction may overflow without a focusable child. */
function StartScrollArea({ children }: { children: ReactNode }) {
  const t = useTranslations();
  const { getViewportProps, getContentProps } = useScrollableArea({
    axis: "block",
    overscroll: "contain",
    keyboardAccess: {
      owner: "contentOrViewport",
      role: "group",
      label: t("chat_conversation_label")
    }
  });
  return (
    <div
      {...getViewportProps<HTMLDivElement>({
        className:
          "focus-visible:outline-ring min-h-0 flex-1 focus-visible:outline-2 focus-visible:-outline-offset-2"
      })}
    >
      <div {...getContentProps<HTMLDivElement>({ className: "flex min-h-full flex-col" })}>
        {children}
      </div>
    </div>
  );
}

type ChatViewProps = {
  leaveConfirmationRef?: Ref<LeaveConfirmationHandle>;
  /** The page header's Felsökning button opens the latest answer's debug view through it. */
  debugRef?: Ref<ChatDebugHandle>;
  /** Whether `debugRef` has a saved answer to open: the header enables Felsökning by it. */
  onDebugReadyChange?: (ready: boolean) => void;
  partner: ChatPartner;
  initialSessionId?: string | null;
  testDraftSpecialists?: boolean;
  initialMessages?: EneoUIMessage[];
  /**
   * Replaces a conversation that was just deleted: the control that deleted it
   * may be gone, so the composer takes focus if focus was lost.
   */
  focusComposerIfLost?: boolean;
  onSessionCreated?: (sessionId: string) => void;
  /** Start a fresh conversation (offered when the context estimate overflows). */
  onNewConversation?: () => void;
  /** The generated title of a new conversation. */
  onTitle?: (title: string) => void;
  /**
   * The list got its first message (a question was sent) or lost it again (a
   * first question that failed before it was sent returns to the composer).
   */
  onStartedChange?: (started: boolean) => void;
  /** A responsive host must keep this view mounted while a turn or draft belongs to it. */
  onWorkChange?: (active: boolean) => void;
  /** Only the message box and its uploads can follow a mode change into a new session. */
  onDraftChange?: (hasInput: boolean) => void;
  /** Interactive model picker shown in the composer (default-assistant only). */
  modelSelector?: ReactNode;
  /** The personal chat: its Skills share the composer's Verktyg control. */
  withSkills?: boolean;
  activity: ActivityState | null;
  onActivityChange: (next: ActivityState | null) => void;
  /** The row the side panel measures, and whether the conversation is on screen. */
  layout?: SidePanelLayout;
  /** The chat is a column of a wider page: an answer's activity stays inside it. */
  inColumn?: boolean;
  /**
   * A tool call of this visit reached its result or failed, once per call
   * (calls already in `initialMessages` are not reported). For a page that
   * shows what the conversation's tools change, such as a flow's definition.
   */
  onToolCallFinished?: (call: ToolCallRecord) => void;
  /** An answer ended: finished, stopped or failed. */
  onAnswerFinished?: () => void;
  /**
   * Outline level of the start state's heading: 1 (default) on a chat page,
   * lower where the chat sits inside a page with its own h1.
   */
  startHeadingLevel?: StartHeadingLevel;
  /** What the conversation can refer to (the flow chat's steps and values). */
  references?: ChatReferences;
  /** A card the page draws for a tool call of an answer (the flow chat's run card). */
  toolCards?: ToolCards;
  /** Controls after the composer's pills (the flow chat's Fråga/Redigera picker). */
  footerActions?: (sending: boolean, hasAnswerDraft: boolean, draft: string) => ReactNode;
  /** Keep the unsent draft mounted while a replacement conversation is loading. */
  conversation?: { key: string; fallback?: ReactNode; preserveOnSearchChange?: boolean };
  /** Explain a temporary hold on sending. Text, files and card answers stay editable. */
  sendUnavailable?: string;
  checkPublication?: PublicationCheck;
  /** Recheck the state at send time, even before a new hold has rendered. */
  recheckSend?: (question: string) => string | undefined;
  /** Capture the displayed flow mode before uploads and partner saves can delay a send. */
  flowDraftEditingAllowed?: boolean;
  /** Explain the effect of answering a question separately from the draft. */
  answerContext?: { hint: string; readOnly: boolean };
  /** The text field's placeholder, when the page has a better one than "Fråga …". */
  placeholder?: string;
  /** The text field's name, when the page names it by more than its partner (the flow chat's mode). */
  composerLabel?: string;
};

// The text and the upload owner can outlive a session when a mode change
// starts an empty conversation. History, answers, retries and quotes cannot.
function useComposerDraft({ partner, initialSessionId }: ChatViewProps) {
  const { user, tenant } = useAppContext();
  const text = useChatDraft(
    chatDraftOwner(tenant.id, user.id),
    `${partner.type}:${partner.id}:${initialSessionId ?? "new"}`
  );
  const attachments = useAttachments(partner);
  const hasInput = text[0].trim() !== "" || attachments.attachments.length > 0;
  return { text, attachments, hasInput };
}

/** Remount for a new draft. The conversation itself always follows the session. */
export function ChatView(props: ChatViewProps) {
  const draft = useComposerDraft(props);
  const [sessionWork, setSessionWork] = useState(false);
  const { onWorkChange, onDraftChange } = props;
  useLayoutEffect(() => {
    if (!draft.hasInput || !onDraftChange) return;
    onDraftChange(true);
    return () => onDraftChange(false);
  }, [draft.hasInput, onDraftChange]);
  // A loading conversation has no mounted view. Its draft still needs the
  // workspace, even if a keyboard or a split screen changes the layout.
  const active = draft.hasInput || sessionWork;
  useLayoutEffect(() => {
    if (!active || !onWorkChange) return;
    onWorkChange(true);
    return () => onWorkChange(false);
  }, [active, onWorkChange]);
  // While mounted, LeaveConfirmation handles both router navigation and
  // beforeunload for the draft, pending sends and follow-up answers.
  useBeforeUnloadWarning(Boolean(props.conversation?.fallback) && draft.hasInput);
  if (props.conversation?.fallback) return props.conversation.fallback;
  return (
    <SidePanelProvider key={props.conversation?.key}>
      <ConversationView
        {...props}
        draft={draft}
        onWorkChange={onWorkChange ? setSessionWork : undefined}
      />
    </SidePanelProvider>
  );
}

function ConversationView({
  draft: {
    text: [input, setInput, { askOnly, restore }],
    hasInput,
    attachments
  },
  leaveConfirmationRef,
  conversation,
  debugRef,
  onDebugReadyChange,
  partner,
  initialSessionId = null,
  testDraftSpecialists = false,
  initialMessages = [],
  focusComposerIfLost = false,
  onSessionCreated,
  onNewConversation,
  onTitle,
  onStartedChange,
  onWorkChange,
  modelSelector,
  withSkills = false,
  activity,
  onActivityChange,
  layout,
  inColumn,
  onToolCallFinished,
  onAnswerFinished,
  startHeadingLevel,
  references,
  toolCards,
  footerActions,
  sendUnavailable,
  recheckSend,
  checkPublication,
  flowDraftEditingAllowed,
  answerContext,
  placeholder,
  composerLabel: label
}: ChatViewProps & { draft: ReturnType<typeof useComposerDraft> }) {
  const t = useTranslations();
  const { can } = useAppContext();
  const queryClient = useQueryClient();
  const panel = useSidePanel()!;
  // The Felsök tab reads a saved turn's diagnostics; group chats have none.
  const debugAvailable = can("assistant_debug") && partner.type !== "group-chat";
  // Only people who can edit a group chat can act on the newer way (the same
  // permission gives the header its editor link). It scrolls with the conversation.
  const groupChatNotice =
    partner.type === "group-chat" && partner.permissions?.includes("edit") ? (
      <GroupChatDeprecationLine className="mx-auto w-full max-w-[712px] shrink-0 px-4 pt-4" />
    ) : null;
  // Astryx's shared polite live region (mounted empty, cleared after a moment):
  // only "Svaret är klart", errors and tool approvals go there, never tokens.
  const announce = useAnnounce();
  const online = useOnline();
  const approvals = useToolApprovalState();
  const [timings] = useState(() => new ActivityTimings());
  useSyncExternalStore(timings.subscribe, timings.getVersion);
  const toolChoices = useToolChoices(partner, testDraftSpecialists);
  // Like the runtime functions, this choice belongs to the mounted conversation.
  // Sketching uses the internal flow server, not a provider in the space.
  const [sketchEnabled, setSketchEnabled] = useState(true);
  const flowSketch =
    flowDraftEditingAllowed === undefined
      ? undefined
      : {
          enabled: toolChoices.modelSupportsTools && sketchEnabled,
          onChange: setSketchEnabled
        };

  const [mentionId, setMentionId] = useState<string>(NO_MENTION);
  const fileInput = useRef<HTMLInputElement>(null);
  // Ref for event-time reads (send body, onFinish); state for render-time
  // consumers (preflight). Both are set together when data-session arrives.
  const sessionIdRef = useRef<string | null>(initialSessionId);
  const [sessionId, setSessionId] = useState<string | null>(initialSessionId);
  const [liveAnswering, setLiveAnswering] = useState<{ id: string; handle: string } | null>(null);
  const [streamError, setStreamError] = useState<EneoDataParts["error"] | null>(null);
  const streamErrorRef = useRef<EneoDataParts["error"] | null>(null);
  const streamStartedRef = useRef(false);
  // A retry can own temporary uploads that do not belong in the current draft.
  // The same upload owner as the composer cleans them up on discard or unmount.
  const retryUploads = useFileUploads();
  const hasRetryUploads = retryUploads.files.length > 0;
  const pendingSendRef = useRef<{
    question: SentQuestion;
    fromOpenCard: boolean;
    suspendedCard?: RecoverableCard;
    restoreText: boolean;
    attachments: Attachment[];
  } | null>(null);
  const [pendingQuestion, setPendingQuestion] = useState<PendingQuestionState | null>(null);
  // A question whose files are on the server, waiting in the conversation for a
  // model or reasoning switch to be saved before its request is issued.
  const [queuedQuestion, setQueuedQuestion] = useState<{
    text: string;
    files: SentFiles;
    returnTo: ReturnTarget;
  } | null>(null);
  // A reload or a closed tab ends what is typed or attached and not yet sent: the
  // draft survives a reload but not a closed tab, and files survive neither.
  // A question taken out of the composer is still unsent while it waits for a model or
  // reasoning switch to be saved (`queuedQuestion`) or for its uploads (`pendingQuestion`).
  // Leaving the chat inside the app asks about the same.
  const waitingToSend = queuedQuestion !== null || pendingQuestion !== null;
  // Ends the wait of a question not yet sent, for its uploads or a partner
  // save (a stop while it waits).
  const pendingAbort = useRef<AbortController | null>(null);
  // A mode or settings check can fail while a send is waiting for files
  // or a model save. Use Stop's recovery path before the request can leave.
  useLayoutEffect(() => {
    if (sendUnavailable && pendingAbort.current) {
      pendingAbort.current.abort();
      announce(sendUnavailable);
    }
  }, [sendUnavailable, announce]);
  // The last question and its files, for "Försök igen" after an error.
  // A conversation saved with its last question unanswered (the turn failed
  // or was stopped at once) opens with the failure row and its retry.
  const [unanswered, setUnanswered] = useState(() => {
    const last = initialMessages.at(-1);
    return last?.role === "user" && last.metadata?.unanswered === true ? last : null;
  });
  const [answerDraft, setAnswerDraft] = useState<AnswerDraft>();
  const [recoveredCard, setRecoveredCard] = useState<RecoverableCard>();
  const [lastQuestion, setLastQuestion] = useState<SentQuestion | null>(
    () =>
      unanswered && {
        text: unanswered.parts.find((part) => part.type === "text")?.text ?? "",
        files: unanswered.metadata?.files ?? [],
        tools: partner.type === "group-chat" ? unanswered.metadata?.retryTools : null
      }
  );
  // Only an automatic restoration belongs to Retry. Typing the same
  // words again starts a separate draft, even in the same mode.
  const [restoredQuestion, setRestoredQuestion] = useState<SentQuestion>();
  function rememberRestoredQuestion(question: SentQuestion | undefined) {
    setRestoredQuestion(question);
    if (question) setMentionId(question.tools?.assistants[0]?.id ?? NO_MENTION);
  }
  const changeInput = useCallback(
    (value: string) => {
      setRestoredQuestion(undefined);
      setInput(value);
    },
    [setInput]
  );
  const isNewSession = useRef(initialSessionId === null);
  // False once the view unmounted: its stream may still be running.
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      // The composer may survive a change of conversation. Return a
      // question still waiting for its files before the view goes away.
      pendingAbort.current?.abort();
    };
  }, []);
  // What the context window holds after the last turn: the final provider
  // request's counts. The cumulative prompt/completion sums every tool round
  // (each re-sends the conversation) and only stands in for rows saved
  // before the final request's counts were recorded.
  const [lockedTokens, setLockedTokens] = useState(() => {
    const tokens = initialMessages[initialMessages.length - 1]?.metadata?.tokens;
    return {
      input: tokens?.contextPrompt ?? tokens?.prompt ?? 0,
      output: tokens?.contextCompletion ?? tokens?.completion ?? 0
    };
  });
  // Running conversation total, seeded from history (sum of each turn's
  // prompt+completion), then incremented per live token-usage event.
  const [cumulative, setCumulative] = useState(() => {
    let tokens = 0;
    let turns = 0;
    for (const message of initialMessages) {
      if (message.role !== "assistant") continue;
      const turnTokens =
        (message.metadata?.tokens?.prompt ?? 0) + (message.metadata?.tokens?.completion ?? 0);
      if (turnTokens > 0) {
        tokens += turnTokens;
        turns += 1;
      }
    }
    return { tokens, turns };
  });

  // Focus hand-off: the first question swaps the start composer for the
  // docked one (and a first question that fails before it is sent swaps
  // back); keep keyboard focus in the composer (WCAG 2.4.3).
  const dockElement = useRef<HTMLDivElement | null>(null);
  const dockInputRef = useRef<ComposerHandle>(null);
  const startInputRef = useRef<ComposerHandle>(null);
  const startDockInputRef = useRef<ComposerHandle>(null);
  const phone = useMediaQuery(checkPublication ? PHONE_SCREEN_QUERY : PHONE);
  // A chat column is narrow even on desktop. Keep the same editor when
  // switching to its phone tab so inline tokens and the caret survive.
  const startDocked = useMediaQuery(DOCK_START) || inColumn === true;
  /** The start composer's field the user has: docked or centred (DOCK_START). */
  const startInput = () => (startDocked ? startDockInputRef : startInputRef).current;
  const startField = useEffectEvent(startInput);
  const answerField = useRef<HTMLTextAreaElement>(null);
  const retryButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<ReturnTarget | null>(null);
  // Crossing DOCK_START (a window or an iPad's split view resized) swaps the start
  // composer's place, and the field being typed in goes with it: the new
  // one takes the focus. A removed field fires no blur, so this stays set.
  const startHadFocus = useRef(false);
  const trackStartFocus = {
    onFocus: () => void (startHadFocus.current = true),
    onBlur: () => void (startHadFocus.current = false)
  };
  useEffect(() => {
    if (startHadFocus.current && document.activeElement === document.body) startField()?.focus();
  }, [startDocked]);
  const rescue = useFocusRescue();
  useEffect(() => {
    if (focusComposerIfLost)
      rescue(() => dockInputRef.current?.element ?? startField()?.element ?? null);
  }, [focusComposerIfLost, rescue]);

  const transport = useMemo(() => createChatTransport(), []);
  const { messages, sendMessage, setMessages, status, stop, error, clearError } =
    useChat<EneoUIMessage>({
      transport,
      messages: initialMessages,
      // Backend forwards one SSE delta per provider token; coalesce UI updates to
      // ~20/s so fast streams don't re-parse markdown on every token (the Svelte
      // app frame-buffered for the same reason). Tune up for snappier, down for calmer.
      experimental_throttle: 50,
      onData: (part) => {
        if (part.type === "data-session") {
          streamStartedRef.current = true;
          // The question went through: its attachments won't come back.
          const pending = pendingSendRef.current;
          if (pending) releasePreviews(pending.attachments.splice(0));
          if (!sessionIdRef.current) {
            sessionIdRef.current = part.data.session_id;
            setSessionId(part.data.session_id);
            if (mounted.current) onSessionCreated?.(part.data.session_id);
          }
          setLiveAnswering(part.data.answering_assistant ?? null);
        }
        if (part.type === "data-error") {
          streamErrorRef.current = part.data;
          setStreamError(part.data);
        }
        const approval = approvalForPart(part);
        if (approval?.status === "pending" && mounted.current) {
          const names = approval.tools.map((tool) => toolLabel(tool, t)).join(", ");
          const actions = approval.tools.every((tool) => namesAction(tool, t));
          announce(
            t(actions ? "chat_announce_tool_approval_action" : "chat_announce_tool_approval", {
              tools: names
            })
          );
        }
        if (part.type === "data-token-usage") {
          setLockedTokens({
            input: part.data.context_prompt_tokens ?? part.data.prompt_tokens ?? 0,
            output: part.data.context_completion_tokens ?? part.data.completion_tokens ?? 0
          });
          timings.markTokens(part.data.completion_tokens ?? 0);
          const turnTokens = part.data.turn_tokens ?? 0;
          if (turnTokens > 0) {
            setCumulative((current) => ({
              tokens: current.tokens + turnTokens,
              turns: current.turns + 1
            }));
          }
        }
      },
      onError: (failure) => {
        const pending = pendingSendRef.current;
        pendingSendRef.current = null;
        if (!mounted.current) {
          if (pending) releasePreviews(pending.attachments);
          return;
        }
        const described = describeChatFailure(failure, streamErrorRef.current, t);
        announce(described.message);
        if (!pending) return;
        const { question, fromOpenCard } = pending;
        const restoreDraft =
          pending.restoreText &&
          !retryInAsk(question) &&
          !hasInput &&
          !panel.quote &&
          mentionId === NO_MENTION;
        if (restoreDraft && (!streamStartedRef.current || described.context)) {
          rememberRestoredQuestion(question);
          restore(question.text, question.flowDraftEditingAllowed === false);
        }
        if (streamStartedRef.current) {
          // Keep the accepted turn and its server-owned files in history.
          if (described.context && question.cardAnswer && !pending.suspendedCard) {
            // The answer needs editing, including when retried from history.
            setRecoveredCard({ card: question.cardAnswer.card, retry: question });
            setAnswerDraft(question.cardAnswer.draft);
          } else {
            // An unsubmitted answer belongs to its own question. Never revive
            // an older question after a newer one has taken its place.
            setRecoveredCard(pending.suspendedCard);
          }
          return;
        }
        // Keep focus in the composer when a failed first send reopens the start view.
        if (fromOpenCard && question.cardAnswer) {
          setRecoveredCard({ card: question.cardAnswer.card, retry: question });
        }
        if (pending.attachments.length) {
          const owner = restoreDraft ? attachments : retryUploads;
          owner.restore(pending.attachments);
        }
        setMessages((current) => {
          const last = current.at(-1);
          if (
            last?.role === "user" &&
            last.parts.some((part) => part.type === "text" && part.text === question.text)
          ) {
            // useChat applies this at once, before the view re-renders.
            if (current.length === 1 && dockElement.current?.contains(document.activeElement)) {
              returnFocus.current = "composer";
            }
            return current.slice(0, -1);
          }
          return current;
        });
      },
      onFinish: async ({ isAbort, isError }) => {
        const pending = pendingSendRef.current;
        pendingSendRef.current = null;
        if (pending) releasePreviews(pending.attachments);
        if (mounted.current) {
          if (!isError) setRecoveredCard(isAbort ? pending?.suspendedCard : undefined);
          if (isAbort) announce(t("chat_announce_stopped"));
          else if (!isError) announce(t("chat_announce_answer_ready"));
          onAnswerFinished?.();
        }
        // Auto-title after the first exchange of a fresh conversation (also when
        // the view has gone: the history then lists it under its title).
        if (isNewSession.current && sessionIdRef.current) {
          isNewSession.current = false;
          try {
            const { data } = await browserApi.POST("/api/v1/conversations/{session_id}/title/", {
              params: { path: { session_id: sessionIdRef.current } }
            });
            if (data?.name && mounted.current) onTitle?.(data.name);
          } catch {
            // Title generation is a nicety; ignore failures.
          }
        }
        invalidateConversationLists(queryClient, historyQueryKey(partner));
      }
    });

  const busy = status === "submitted" || status === "streaming";
  const sending = busy || waitingToSend;
  // A rejected turn can remain in history after the question. A newer question wins.
  const openQuestion = questionToAnswer(messages, busy) ?? (busy ? null : recoveredCard?.card);
  // Set a card aside while a message waits. A stop restores the same
  // question and answer without announcing it as a new question.
  const visibleQuestion = waitingToSend ? null : openQuestion;
  const openQuestionId = openQuestion?.toolCallId ?? null;
  const [replacement, setReplacement] = useState<{
    draft: AnswerDraft;
    editing: boolean | undefined;
    message:
      | { source: "composer"; text: string; quote: PreviewQuote | null; keys: string[] }
      | { source: "retry"; previous: SentQuestion };
  }>();
  const currentAnswer = sameQuestion(answerDraft, openQuestion) ? answerDraft : undefined;
  // A separate message can fail while a recovered card is still editable.
  const retryInCard = [lastQuestion, recoveredCard?.retry].find((question) =>
    sameQuestion(question?.cardAnswer?.card, currentAnswer)
  );
  // A retry can only narrow the original mode. Reopened unanswered
  // messages have no recorded mode, so retry those in Ask too.
  const retryInAsk = (previous: SentQuestion) =>
    flowDraftEditingAllowed && previous.flowDraftEditingAllowed !== true;
  const openQuestionText = openQuestion
    ? (references?.plainText?.(openQuestion.question) ?? openQuestion.question)
    : null;
  useEffect(() => {
    // A new question is announced; focus stays where the person has it.
    if (openQuestionId && openQuestionText) {
      announce(t("chat_announce_question", { question: openQuestionText }));
    }
  }, [announce, openQuestionId, openQuestionText, t]);

  const answering = Boolean(currentAnswer?.picked.length || currentAnswer?.other.trim());
  const unsent = hasInput || hasRetryUploads || waitingToSend || answering;
  const hasWork = sending || panel.dirty || Boolean(panel.quote) || answering || hasRetryUploads;
  useLayoutEffect(() => {
    if (!hasWork || !onWorkChange) return;
    onWorkChange(true);
    return () => onWorkChange(false);
  }, [hasWork, onWorkChange]);

  // Record client-side step timings for the answer being streamed.
  useEffect(() => {
    timings.observe(messages, busy, Date.now());
  }, [timings, messages, busy]);

  // What the conversation has to show in the side panel.
  const documentsNow = useMemo(
    () =>
      conversationDocuments(
        messages.map((message) => ({
          files: messageGeneratedFiles(message),
          calls: messageToolCalls(message)
        }))
      ),
    [messages]
  );
  // A streamed chunk rarely changes the documents: keep them by content so
  // finished messages keep the same props.
  const documentsKey = useMemo(
    () => documentsNow.documents.map((document) => previewFilesKey(document.versions)).join("\n"),
    [documentsNow]
  );
  // eslint-disable-next-line react-hooks/exhaustive-deps -- compared by content
  const documents = useMemo(() => documentsNow, [documentsKey]);
  const uploads = useMemo(() => conversationUploads(messages), [messages]);
  const allFilesNow = useMemo<PreviewFile[]>(
    () => [...uploads, ...messages.flatMap(messageGeneratedFiles)],
    [uploads, messages]
  );
  const allFilesKey = useMemo(() => previewFilesKey(allFilesNow), [allFilesNow]);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- compared by content
  const allFiles = useMemo(() => allFilesNow, [allFilesKey]);
  const panelContents: PanelContents = {
    views: messages
      .flatMap(messageAppViewCalls)
      .filter((call) => panel.offeredViews.has(call.toolCallId))
      .reverse()
      .map((call) => ({
        id: call.toolCallId,
        title: appViewTitle(call, t),
        subject: appViewSubject(call),
        shown: panel.viewCallId === call.toolCallId,
        open: () => panel.openView(call.toolCallId)
      })),
    documents: documents.documents,
    uploads,
    uploadGroups: conversationUploadGroups(messages, uploads)
  };
  const versionsOf = (file: PreviewFile) => documents.versionsOf(file.id);
  // A Markdown document the assistant made here can be handed over as Word or
  // PDF: the assistant's own document tool renders it, when it has one.
  const exportOf = (file: PreviewFile) =>
    sessionId && isExportableDocument(file) && documents.versionsOf(file.id).length > 0
      ? documentExport(sessionId, file.id)
      : null;
  // A reader's edit of such a document is saved as its next version, which
  // joins the answer that holds the version it was edited from, as the
  // backend has stored it, so the documents update without a reload.
  const saverOf = (file: PreviewFile): DocumentSaver | null =>
    sessionId && isExportableDocument(file) && documents.versionsOf(file.id).length > 0
      ? {
          save: async (content) => {
            const version = await saveDocumentVersion(sessionId, file.id, content);
            setMessages((current) => addGeneratedFile(current, version));
            return version;
          }
        }
      : null;

  // The panel and an answer's activity share the side region, one at a time.
  const panelOpen = panel.occupant.kind !== "closed";
  useEffect(() => {
    if (activity) panel.closeAll();
  }, [activity, panel]);
  useEffect(() => {
    if (panelOpen) onActivityChange(null);
  }, [panelOpen, onActivityChange]);

  // The panel follows the answer being written: a document draft shows there
  // while the assistant writes it, and a file created in the live turn takes
  // it over, so an edit is seen without reopening anything. Files of a
  // conversation loaded from history are only noted, never opened.
  useEffect(() => {
    if (busy) panel.beginAnswer();
    else panel.endDraft();
  }, [busy, panel]);
  const last = messages.at(-1);
  const liveCalls = useMemo(
    () => (busy && last?.role === "assistant" ? messageToolCalls(last) : []),
    [busy, last]
  );
  const liveFiles = useMemo(
    () => (busy && last?.role === "assistant" ? messageGeneratedFiles(last) : []),
    [busy, last]
  );
  // The newest document being written: actual text as it arrives.
  const liveDraft = useMemo(() => {
    for (let index = liveCalls.length - 1; index >= 0; index--) {
      const call = liveCalls[index]!;
      const draft = documentDraft(
        call,
        call.input,
        liveFiles.some((file) => file.toolCallId === call.toolCallId)
      );
      if (draft) return draft;
    }
    return null;
  }, [liveCalls, liveFiles]);
  useEffect(() => {
    if (liveDraft) panel.write(liveDraft);
  }, [liveDraft, panel]);
  const arrivedFiles = useRef(new Set<string>());
  useEffect(() => {
    for (const file of liveFiles) {
      if (!file.id || !file.toolCallId || arrivedFiles.current.has(file.id)) continue;
      // Files arrive with their call's id, so hidden analysis exports never
      // replace the reader's preview: only a document the model wrote opens.
      arrivedFiles.current.add(file.id);
      const call = liveCalls.find((candidate) => candidate.toolCallId === file.toolCallId);
      if (call?.purpose !== "file_creation" || !panel.canPreview(file)) continue;
      // A call for a Word or PDF file leaves its text as a Markdown document
      // too. That document is what the panel shows; the file is its download.
      const text = liveFiles.find(
        (candidate) =>
          candidate.id &&
          candidate.toolCallId === file.toolCallId &&
          previewKindOf(candidate) === "markdown"
      );
      if (text && text.id !== file.id) continue;
      const changed = editedPassage(call.input);
      panel.arrive(file, changed ? { text: changed, locator: null } : null, call.toolCallId);
    }
  }, [liveFiles, liveCalls, panel]);

  // A view may offer text only while the composer can accept it.
  useLayoutEffect(() => {
    if (waitingToSend) return;
    return panel.onSuggestion((text) => {
      setInput((current) => (current.trim() ? `${current}\n${text}` : text));
      dockInputRef.current?.focus();
    });
  }, [panel, setInput, waitingToSend]);

  const { estimate: preflight, pending: preflightPending } = usePreflight({
    question: input,
    revision: partner.preflightRevision ?? partner.completionModel?.id,
    fileIds: attachments.fileIds,
    sessionId,
    assistantId: sessionId || partner.type === "group-chat" ? null : partner.id,
    groupChatId: !sessionId && partner.type === "group-chat" ? partner.id : null
  });

  const usage = deriveContextUsage({
    preflight,
    lockedInputTokens: lockedTokens.input,
    lockedOutputTokens: lockedTokens.output,
    fallbackContextLimit: partner.completionModel?.token_limit ?? 0
  });

  const openAttachmentDialog = useCallback(() => {
    fileInput.current?.click();
  }, []);

  // Tool calls that had finished before this visit are not news; the first
  // run takes them as seen.
  const seenToolCalls = useRef<Set<string> | null>(null);
  const reportToolCall = useEffectEvent((call: ToolCallRecord) => onToolCallFinished?.(call));
  useEffect(() => {
    if (seenToolCalls.current === null) {
      seenToolCalls.current = new Set(finishedToolCallIds(messages));
      return;
    }
    for (const call of newlyFinishedToolCalls(messages, seenToolCalls.current)) {
      reportToolCall(call);
    }
  }, [messages]);

  // A question that has left the composer keeps the view in the conversation while
  // it waits, for its uploads and then a partner save, until `sendMessage` adds it.
  const started = messages.length > 0 || pendingQuestion !== null || queuedQuestion !== null;

  // A tool waiting for a decision in the latest answer: on a phone the
  // decision takes the composer's place (decision 26); wider, the card in
  // the conversation is the place.
  const lastMessage = messages.at(-1);
  const waitingApproval =
    lastMessage?.role === "assistant"
      ? lastMessage.parts
          .map(approvalForPart)
          .findLast(
            (approval) =>
              approval?.status === "pending" &&
              pendingTools(approval, approvals.decisions).length > 0
          )
      : undefined;
  // A broken stream gives the composer back with its retry action.
  const decisionBar = phone === true && busy ? (waitingApproval ?? null) : null;
  // The decision is made: the composer is back where the bar was, and the
  // focus goes with it if it had none left.
  const barApprovalId = decisionBar?.approval_id ?? null;
  const approvalDetails = references?.approvalDetails;
  const activeApprovalId = busy ? waitingApproval?.approval_id : undefined;
  const approvalsHere = useMemo<ToolApprovals>(
    () => ({
      ...approvals,
      barApprovalId,
      publication:
        activeApprovalId && checkPublication
          ? { id: activeApprovalId, check: checkPublication }
          : undefined,
      approvalDetails: approvalDetails && ((tool) => approvalDetails(tool, allFiles))
    }),
    [approvals, barApprovalId, approvalDetails, allFiles, activeApprovalId, checkPublication]
  );
  const deciding = decisionBar !== null;
  const wasDeciding = useRef(false);
  useEffect(() => {
    if (wasDeciding.current && !deciding && document.activeElement === document.body) {
      dockInputRef.current?.focus();
    }
    wasDeciding.current = deciding;
  }, [deciding]);
  const reportStarted = useEffectEvent((value: boolean) => onStartedChange?.(value));
  useEffect(() => {
    reportStarted(started);
  }, [started]);
  useEffect(() => {
    const target = returnFocus.current;
    returnFocus.current = null;
    if (target === "answer" && answerField.current) answerField.current.focus();
    else if (target === "retry" && retryButton.current) retryButton.current.focus();
    else if (target) (started ? dockInputRef.current : startField())?.focus();
  }, [started, waitingToSend, replacement]);

  /** The files a batch of composer attachments travels as: ids for the request, names for the chips. */
  const sentFiles = (batch: readonly Attachment[]): SentFiles =>
    batch.flatMap((attachment) =>
      attachment.fileId
        ? [
            {
              id: attachment.fileId,
              name: attachment.name,
              mimetype: attachment.mimetype,
              size: attachment.size
            }
          ]
        : []
    ) as SentFiles;

  /** The request options as they stand now, for the question leaving the composer. */
  function requestOptions(retry: SentQuestion | undefined, keepReadOnly: boolean): SendRequest {
    const mention =
      partner.type === "group-chat" && mentionId !== NO_MENTION
        ? partner.mentionableAssistants?.find((assistant) => assistant.id === mentionId)
        : undefined;
    const tools = mention ? { assistants: [{ id: mention.id, handle: mention.handle }] } : null;
    const mcpOptions = mcpConversationOptions({
      servers: toolChoices.mcpServers,
      disabledServerIds: toolChoices.disabledMcpServerIds,
      autoAcceptTools: toolChoices.autoAcceptTools,
      supportsToolApproval: partner.type !== "group-chat"
    });
    return {
      // A retry belongs to its original recipient, even when the new draft mentions someone else.
      tools: retry ? (retry.tools ?? null) : tools,
      // The assistant may end a turn with a question; the dock shows it.
      allow_questions: partner.type !== "group-chat" ? true : undefined,
      flow_draft_editing_allowed:
        keepReadOnly || (retry && retryInAsk(retry)) ? false : flowDraftEditingAllowed,
      flow_sketch_enabled: flowSketch?.enabled,
      disabled_capabilities: disabledCapabilitiesForRequest(toolChoices.disabledCapabilities),
      ...mcpOptions
    };
  }

  function canDispatch(question: string) {
    if (sendUnavailable) {
      announce(sendUnavailable);
      return false;
    }
    const reason = recheckSend?.(question);
    // A changed but valid mode has no persistent hold to explain the stop.
    if (reason) toast.warning(reason);
    return !reason;
  }

  /**
   * A retry repeats a failed question's attachments
   * ("Försök igen"), which leave the composer if they were put back there.
   * Attachments still uploading do not hold the question back: it leaves the
   * composer at once and waits in the conversation until all of them are on
   * the server (`awaitUploads`), or is withdrawn if they never are.
   */
  function sendQuestion(
    question: string,
    source: "composer" | CardAnswer | SentQuestion,
    confirmed?: AnswerDraft
  ) {
    // A partial stream can already show a different card when a retry starts.
    const retry = source !== "composer" && "files" in source ? source : undefined;
    const cardAnswer = source !== "composer" && "card" in source ? source : retry?.cardAnswer;
    const fromComposer = source === "composer";
    if (!question || sending || blockedFor(fromComposer)) return;
    if (!canDispatch(question)) return;
    if (partnerCannotAnswer(partner)) {
      // A retry after the partner lost its model or members: said at the
      // composer as its own send says it, the draft and files left there.
      (started ? dockInputRef.current : startInput())?.focus();
      announce(t("no_completion_model_description"));
      return;
    }
    // Only the latest question can be answered. Sending a different message
    // would retire this card, including a selection with no typed answer.
    if (answerContext && answering && currentAnswer && currentAnswer !== confirmed) {
      const draft = { draft: currentAnswer, editing: flowDraftEditingAllowed };
      if (fromComposer) {
        const keys = attachments.attachments.map((file) => file.key);
        setReplacement({ ...draft, message: { source, text: question, quote: panel.quote, keys } });
        return;
      }
      if (retry && retry !== retryInCard) {
        setReplacement({ ...draft, message: { source: "retry", previous: retry } });
        return;
      }
    }
    const request = requestOptions(retry, source === "composer" && askOnly);
    if (cardAnswer) {
      // The card owns only its answer. Leave the draft, files and quote
      // where the person put them, even if an upload is still pending.
      dockInputRef.current?.focus();
      issue(question, [], request, cardAnswer, false);
      return;
    }
    const resendFiles = retry?.files;
    // A quote from a file or a view opens the question; it is sent once.
    const quote = resendFiles ? null : panel.quote;
    const text = resendFiles ? question : composeQuotedQuestion(quote, question);
    if (!resendFiles) panel.clearQuote();
    const first = !started;
    if (first) {
      // A tapped Send button holds no focus in Safari: a question from the
      // composer keeps it in the composer whatever has focus now.
      if (fromComposer || document.activeElement?.closest("[data-start-composer]")) {
        returnFocus.current = "composer";
      }
    }
    const batch = attachments.attachments;
    // A retry can own files or an Ask restriction independently of a new draft.
    const keepInLog =
      retry &&
      (retryInAsk(retry) ||
        retry.files.length > 0 ||
        batch.length > 0 ||
        panel.quote !== null ||
        ((input.trim() !== "" || mentionId !== NO_MENTION) &&
          (retry !== restoredQuestion || input.trim() !== question)));
    if (!keepInLog) setInput("");

    if (!resendFiles && batch.some((attachment) => attachment.uploading)) {
      const pending: PendingQuestionState = {
        text,
        question,
        quote,
        keys: batch.map((attachment) => attachment.key),
        request
      };
      const controller = new AbortController();
      pendingAbort.current = controller;
      setPendingQuestion(pending);
      // The request is issued once every attachment of the batch is on the
      // server; an upload that fails (which the upload has reported) or a
      // stop takes the question back out instead.
      controller.signal.addEventListener("abort", () => {
        pendingAbort.current = null;
        withdrawQuestion(pending, first);
      });
      attachments.awaitUploads(pending.keys, controller.signal).then(
        (ready) => {
          if (controller.signal.aborted) return;
          if (!canDispatch(pending.question)) {
            controller.abort();
            return;
          }
          pendingAbort.current = null;
          setPendingQuestion(null);
          issue(pending.text, sentFiles(ready), pending.request, pending, first);
        },
        () => controller.abort()
      );
      return;
    }
    const draft = keepInLog ? null : { question, quote, retry, request };
    issue(text, resendFiles ?? sentFiles(batch), request, draft, first);
  }

  /**
   * Issues the request for a question whose files are all on the server;
   * `draft` is what a stop before it goes returns to the composer, and `first`
   * whether that takes the view back to the start state.
   */
  function issue(
    text: string,
    files: SentFiles,
    request: SendRequest,
    draft: QuestionDraft | CardAnswer | null,
    first: boolean
  ) {
    // Previews of an earlier question that never started are no longer needed.
    if (pendingSendRef.current) releasePreviews(pendingSendRef.current.attachments);
    // Uploaded attachments travel as file ids; the metadata renders them as
    // file chips under the question.
    const fromCard = draft !== null && "card" in draft;
    const question: SentQuestion = {
      text,
      files,
      tools: request.tools,
      cardAnswer: fromCard ? draft : undefined,
      flowDraftEditingAllowed: request.flow_draft_editing_allowed
    };
    const fromOpenCard = fromCard && sameQuestion(draft.card, openQuestion);
    const fileIds = new Set(files.map((file) => file.id));
    // A retry can consume its own recovered text, even after switching to Edit.
    // It may put that text back only if the composer can repeat the same request.
    const consumesRestoredText =
      draft === null &&
      restoredQuestion !== undefined &&
      restoredQuestion === lastQuestion &&
      input.trim() === text &&
      !panel.quote &&
      attachments.attachments.every((file) => file.fileId && fileIds.has(file.fileId));
    const composerFiles = attachments.detach(fileIds);
    const pending = {
      question,
      fromOpenCard,
      suspendedCard:
        !fromOpenCard && openQuestion && answering
          ? { card: openQuestion, retry: retryInCard ?? undefined }
          : undefined,
      restoreText:
        draft !== null ? !fromCard : consumesRestoredText && composerFiles.length === fileIds.size,
      attachments: composerFiles
    };
    pendingSendRef.current = pending;

    // The backend wants exactly ONE of session_id/assistant_id/group_chat_id:
    // continuing a session identifies the partner through the session.
    const continuing = sessionIdRef.current !== null;
    const body: ChatSendOptions = {
      session_id: sessionIdRef.current,
      assistant_id: continuing || partner.type === "group-chat" ? null : partner.id,
      group_chat_id: !continuing && partner.type === "group-chat" ? partner.id : null,
      files: files.map((file) => ({ id: file.id })),
      ...request
    };

    const send = () => {
      if (mentionId !== NO_MENTION && (consumesRestoredText || (draft !== null && !fromCard))) {
        setMentionId((current) => (current === mentionId ? NO_MENTION : current));
      }
      // A stopped wait still offers the old retry. Transfer its files only
      // when the request actually goes out, or discard them on a new message.
      if (retryUploads.current().length) {
        pending.attachments.push(...retryUploads.detach(fileIds));
        retryUploads.discard();
      }
      if (consumesRestoredText) setInput("");
      setRestoredQuestion(undefined);
      clearError();
      setUnanswered(null);
      setStreamError(null);
      streamErrorRef.current = null;
      streamStartedRef.current = false;
      setLastQuestion(question);
      timings.markSent();
      // The log is not live (aria-live off), so a screen reader hears nothing between
      // pressing Send and the finished answer unless this says that one is coming.
      // Said when the request goes, not while it still waits for a model save.
      announce(t("chat_announce_generating"));
      return sendMessage({ text, metadata: { files, createdAt: isoNow() } }, { body });
    };
    // A model or reasoning switch made in the composer is saved on the
    // assistant; the backend answers with what is stored, so that save lands first.
    // The question waits in the conversation meanwhile: a stop takes it back, files included.
    if (hasPendingPartnerUpdates()) {
      const controller = new AbortController();
      pendingAbort.current = controller;
      controller.signal.addEventListener("abort", () => {
        pendingAbort.current = null;
        setQueuedQuestion(null);
        const taken = pendingSendRef.current;
        pendingSendRef.current = null;
        // Once the view has gone, this deletes the files instead.
        if (taken) attachments.restore(taken.attachments);
        if (draft && !fromCard) {
          rememberRestoredQuestion(draft.retry);
          withdrawQuestion(draft, first);
        }
      });
      announce(t("chat_saving_settings"));
      setQueuedQuestion({
        text,
        files,
        returnTo: fromOpenCard ? "answer" : fromCard || !draft ? "retry" : "composer"
      });
      void awaitPartnerUpdates().then(() => {
        if (controller.signal.aborted) return;
        // A view that has gone sends nothing, as for a question waiting for its uploads.
        if (!mounted.current || !canDispatch(!draft || fromCard ? text : draft.question)) {
          controller.abort();
          return;
        }
        pendingAbort.current = null;
        // Sent from here on: the request itself outlasts the answer, not the wait.
        setQueuedQuestion(null);
        void send();
      });
    } else void send();
  }

  /** Takes a waiting question back out of the conversation; nothing was sent. */
  function withdrawQuestion(draft: QuestionDraft, first: boolean) {
    setPendingQuestion(null);
    // The draft comes back unless the user has already started a new one.
    restore(draft.question, draft.request.flow_draft_editing_allowed === false);
    panel.restoreQuote(draft.quote);
    // A first question takes the view back to the start state; keep focus in
    // the composer across that swap.
    if (first && dockElement.current?.contains(document.activeElement)) {
      returnFocus.current = "composer";
    }
  }

  // While a question waits for its uploads they are shown on it, not in the composer.
  const pendingKeys = new Set(pendingQuestion?.keys ?? []);
  const pendingUploads: PendingUpload[] = pendingQuestion
    ? attachments.attachments
        .filter((attachment) => pendingKeys.has(attachment.key))
        .map(({ key, name, size, mimetype, uploading }) => ({
          key,
          name,
          size,
          mimetype,
          uploading
        }))
    : [];
  const pendingDone = pendingUploads.filter((upload) => !upload.uploading).length;
  // A question waiting for a partner save shows its files as it did once they were uploaded.
  const queuedUploads: PendingUpload[] = (queuedQuestion?.files ?? []).map(
    ({ id, name, size, mimetype }) => ({ key: id, name, size, mimetype, uploading: false })
  );
  const composerAttachments = {
    ...attachments,
    attachments: pendingQuestion
      ? attachments.attachments.filter((file) => !pendingKeys.has(file.key))
      : attachments.attachments,
    removeAttachment(key: string) {
      const fileId = attachments.attachments.find((file) => file.key === key)?.fileId;
      attachments.removeAttachment(key);
      // Removing a restored upload deletes it. The original request can no longer be sent.
      if (fileId && lastQuestion?.files.some((file) => file.id === fileId)) discardRetry();
    }
  };

  // Attachments still uploading do not block: the question waits for them in
  // the conversation. An empty draft is the composer's to explain.
  const unavailable =
    sendUnavailable ?? (partnerCannotAnswer(partner) ? t("no_completion_model_description") : null);
  const offline = online ? null : t("chat_send_offline");
  const sendBlocked = offline ?? (usage.willExceedContext ? t(contextLimitMessage(usage)) : null);
  // Preflight only measures the composer. Use the same rule for a direct
  // send and a send that needs confirmation because it retires another card.
  const blockedFor = (fromComposer: boolean) => (fromComposer ? sendBlocked : offline);
  const quote = panel.quote;
  const composerQuote = quote
    ? { text: quote.text, source: quote.fileName, onRemove: () => panel.clearQuote() }
    : null;

  const activityMessage = activity
    ? messages.find((message) => message.id === activity.messageId)
    : undefined;
  const activityForPanel = activityMessage
    ? deriveActivity(activityMessage, {
        streaming: busy && activityMessage.id === messages.at(-1)?.id,
        knowledge: partner.knowledge,
        tokens: timings.durations(activityMessage.id)?.tokens ?? null,
        files: conversationFiles(messages)
      })
    : null;

  // Focus returns to the control that opened the panel (pill or citation).
  const activityTrigger = useRef<HTMLElement | null>(null);
  // The answer whose activity took the focus, across presentations (F7).
  const activityFocusedFor = useRef<string | null>(null);
  const claimActivityFocus = useCallback((key: string) => {
    if (activityFocusedFor.current === key) return false;
    activityFocusedFor.current = key;
    return true;
  }, []);
  useEffect(() => {
    if (!activity) activityFocusedFor.current = null;
  }, [activity]);
  const closeActivity = useCallback(() => {
    onActivityChange(null);
    const trigger = activityTrigger.current;
    activityTrigger.current = null;
    if (trigger) requestAnimationFrame(() => trigger.focus());
  }, [onActivityChange]);
  const openActivityId = activity?.messageId;
  const toggleActivity = useCallback(
    (messageId: string, trigger: HTMLElement, request?: ActivityRequest) => {
      const tab = request?.tab ?? "steps";
      // The pill toggles; a citation (or menu item with a tab) opens or switches.
      if (openActivityId === messageId && !request?.tab) {
        closeActivity();
        return;
      }
      activityTrigger.current = trigger;
      onActivityChange({ messageId, tab, source: request?.source ?? null });
    },
    [openActivityId, closeActivity, onActivityChange]
  );
  // The header's Felsökning: the latest saved answer's debug view, its focus
  // returning to the button as from a pill. An answer still being written has
  // nothing saved to inspect yet, so it is never the target, and before the
  // first answer is saved the button waits.
  const debugAnswerId =
    debugAvailable && sessionId !== null
      ? (messages.findLast(
          (message, index) =>
            message.role === "assistant" && !(busy && index === messages.length - 1)
        )?.id ?? null)
      : null;
  const debugReady = debugAnswerId !== null;
  useEffect(() => {
    onDebugReadyChange?.(debugReady);
    // Gone with this conversation: the next one reports its own.
    return () => onDebugReadyChange?.(false);
  }, [debugReady, onDebugReadyChange]);
  useImperativeHandle(
    debugRef,
    () => ({
      openDebug: (trigger) => {
        if (debugAnswerId === null) return false;
        activityTrigger.current = trigger;
        onActivityChange({ messageId: debugAnswerId, tab: "debug", source: null });
        return true;
      }
    }),
    [debugAnswerId, onActivityChange]
  );
  // A call waiting for a decision takes the dock on a phone (decision 26): a
  // sheet over the dock gives way to it, and the focus goes back to what
  // opened the sheet.
  const activityOpen = activity !== null;
  useEffect(() => {
    if (deciding && activityOpen) closeActivity();
  }, [deciding, activityOpen, closeActivity]);

  const failure = sending
    ? null
    : error
      ? describeChatFailure(error, streamError, t)
      : unanswered
        ? { message: t("chat_answer_missing"), details: [] }
        : null;

  const partnerName = displayPartnerName(partner, t);
  const assistantIdentity = useMemo(
    () => ({ id: partner.id, name: partnerName, iconId: partner.iconId }),
    [partner.id, partnerName, partner.iconId]
  );
  const mention =
    partner.type === "group-chat" && (partner.mentionableAssistants?.length ?? 0) > 0 ? (
      <Selector
        label={t("mention")}
        isLabelHidden
        variant="ghost"
        size="sm"
        value={mentionId}
        onChange={(id) => {
          setRestoredQuestion(undefined);
          setMentionId(id);
        }}
        options={[
          { value: NO_MENTION, label: t("mentions") },
          ...partner.mentionableAssistants!.map((assistant) => ({
            value: assistant.id,
            label: `@${assistant.handle}`
          }))
        ]}
      />
    ) : null;

  const toolsProps = {
    flowSketch,
    capabilities: toolChoices.capabilities,
    disabledCapabilities: toolChoices.disabledCapabilities,
    servers: toolChoices.mcpServers,
    disabledServerIds: toolChoices.disabledMcpServerIds,
    autoAcceptTools: toolChoices.autoAcceptTools,
    modelSupportsTools: toolChoices.modelSupportsTools,
    hasSpecialists: toolChoices.hasSpecialists,
    onDisabledToolsChange: toolChoices.setDisabledTools,
    onAutoAcceptToolsChange: toolChoices.setAutoAcceptTools
  };
  const tools = withSkills ? <ChatSkills tools={toolsProps} /> : <ChatTools {...toolsProps} />;

  const composerLabel = label && !askOnly ? label : t("chat_composer_label", { name: partnerName });
  const composerProps = {
    value: input,
    onChange: changeInput,
    onSubmit: () => sendQuestion(input.trim(), "composer"),
    submissionHint:
      askOnly && flowDraftEditingAllowed && !failure ? t("flows_chat_restored_ask") : undefined,
    sendBlocked,
    unavailable,
    busy: sending,
    cancelSendLabel: waitingToSend
      ? t(queuedQuestion?.returnTo === "retry" ? "chat_cancel_retry" : "chat_cancel_send")
      : undefined,
    onStop: () => {
      if (!pendingAbort.current) return void stop();
      returnFocus.current = queuedQuestion?.returnTo ?? "composer";
      pendingAbort.current.abort();
    },
    label: composerLabel,
    placeholder: placeholder ?? composerLabel,
    attachments: composerAttachments,
    onOpenFileDialog: openAttachmentDialog,
    knowledge: partner.knowledge,
    knowledgeMode: partner.knowledgeMode,
    tools,
    mention,
    modelSelector,
    quote: composerQuote,
    triggers: references?.triggers,
    headerActions: references?.headerActions,
    footerActions: footerActions?.(sending, answering, input),
    onInput: references?.onComposer,
    contextBar: (
      <ContextUsageBar
        usage={usage}
        pending={preflightPending}
        fileEstimateMissing={attachments.fileIds.length > 0 && !preflight}
        modelName={partner.completionModel?.name}
        cumulativeTokens={cumulative.tokens}
        turnCount={cumulative.turns}
        onNewConversation={onNewConversation}
      />
    )
  };

  const fileInputElement =
    attachments.maxFiles !== 0 ? (
      <input
        ref={fileInput}
        disabled={waitingToSend}
        type="file"
        multiple
        hidden
        accept={attachments.acceptString}
        onChange={(event) => {
          attachments.addFiles(Array.from(event.target.files ?? []));
          event.target.value = "";
        }}
      />
    ) : null;

  const logRetry = failure && lastQuestion !== retryInCard ? lastQuestion : null;
  const separateFiles = logRetry?.files.some((file) => !attachments.fileIds.includes(file.id));
  const preservedDraft = lastQuestion?.cardAnswer
    ? currentAnswer === lastQuestion.cardAnswer.draft
    : lastQuestion && !separateFiles && restoredQuestion === lastQuestion;
  const answerTooLong = failure?.context && retryInCard && retryInCard === lastQuestion;
  function retryHint(previous: SentQuestion) {
    const ask = retryInAsk(previous);
    if (separateFiles) {
      const count = previous.files.length;
      const resend = t(ask ? "flows_chat_retry_ask_files" : "chat_retry_files", { count });
      const newMessage = t(
        hasRetryUploads ? "chat_retry_temporary_files" : "chat_retry_saved_files",
        { count }
      );
      return `${resend} ${newMessage}`;
    }
    if (!ask) return undefined;
    return t(
      askOnly && previous === restoredQuestion ? "flows_chat_restored_ask" : "flows_chat_retry_ask"
    );
  }
  function discardRetry() {
    retryUploads.discard();
    setRestoredQuestion(undefined);
    setLastQuestion(null);
    clearError();
    (started ? dockInputRef.current : startInput())?.focus();
  }
  const errorNotice = failure ? (
    <ChatFailureNotice
      failure={failure}
      preserved={
        failure.context && preservedDraft
          ? lastQuestion?.cardAnswer
            ? "answer"
            : "question"
          : undefined
      }
      retryRef={retryButton}
      retry={
        logRetry
          ? {
              hint: retryHint(logRetry),
              unavailable: offline,
              uploads: hasRetryUploads
                ? { files: retryUploads.files, discard: discardRetry }
                : undefined,
              send: () => sendQuestion(logRetry.text, logRetry)
            }
          : undefined
      }
      onNewConversation={onNewConversation}
    />
  ) : null;

  // A closed tab loses the draft; a reload also loses unsent attachments.
  const unsentQuestionOnly =
    !panel.dirty && !hasRetryUploads && attachments.attachments.length === 0;
  const leaveConfirmation = (
    <LeaveConfirmation
      ref={leaveConfirmationRef}
      active={panel.dirty || unsent}
      pathnameOnly={conversation?.preserveOnSearchChange}
      title={unsentQuestionOnly ? t("chat_unsent_navigation_title") : undefined}
      description={unsentQuestionOnly ? t("chat_unsent_navigation_description") : undefined}
      confirmLabel={unsentQuestionOnly ? t("chat_unsent_navigation_leave") : undefined}
    />
  );

  if (!started) {
    return (
      <>
        {leaveConfirmation}
        <StartScrollArea>
          {groupChatNotice}
          <StartState
            partner={partner}
            showDescription={flowDraftEditingAllowed === undefined || (!errorNotice && !askOnly)}
            headingLevel={startHeadingLevel}
            composer={
              !startDocked && (
                // Centred under the greeting until the conversation starts.
                <div
                  data-start-composer=""
                  {...trackStartFocus}
                  className="flex w-full flex-col gap-3"
                >
                  {errorNotice}
                  <Composer {...composerProps} variant="start" inputRef={startInputRef} />
                </div>
              )
            }
          />
        </StartScrollArea>
        {startDocked && (
          // Docked from the first frame where it stays once the conversation
          // starts, so nothing moves when the question is sent.
          <ComposerDock>
            <div
              data-start-composer=""
              {...trackStartFocus}
              className="mx-auto flex w-full max-w-[680px] flex-col gap-3"
            >
              {errorNotice}
              <Composer {...composerProps} beforeAnswer inputRef={startDockInputRef} />
            </div>
          </ComposerDock>
        )}
        {/* The upload owner outlives this input when the conversation starts. */}
        {fileInputElement}
      </>
    );
  }

  // The latest answer's activity, offered in the panel's switcher.
  const latestAnswer = messages.findLast((message) => message.role === "assistant");
  const latestActivity =
    latestAnswer &&
    deriveActivity(latestAnswer, { streaming: busy && latestAnswer === messages.at(-1) })
      .hasActivity
      ? {
          detail: t("chat_activity_steps", {
            count: deriveActivity(latestAnswer, { knowledge: partner.knowledge }).steps.length
          }),
          open: () => {
            // Opened from the panel's switcher: closing gives the focus to the
            // panel button (side-panel.tsx), not to an earlier pill.
            activityTrigger.current = null;
            onActivityChange({ messageId: latestAnswer.id, tab: "steps", source: null });
          }
        }
      : null;

  // Uploads keep their keys on success. A failed upload must not silently
  // turn the pending confirmation into permission to send fewer files.
  const pending = replacement?.message;
  const sameMessage =
    pending?.source === "retry"
      ? lastQuestion === pending.previous
      : pending &&
        pending.text === input.trim() &&
        pending.quote === quote &&
        pending.keys.length === attachments.attachments.length &&
        pending.keys.every((key, index) => attachments.attachments[index]?.key === key);
  const canReplace =
    replacement &&
    replacement.draft === currentAnswer &&
    replacement.editing === flowDraftEditingAllowed &&
    sameMessage &&
    !sending &&
    !unavailable &&
    !blockedFor(pending?.source === "composer") &&
    !answerContext?.readOnly;

  return (
    <ToolApprovalsContext value={approvalsHere}>
      {leaveConfirmation}
      {answerContext && (
        <ConfirmDialogControlled
          open={Boolean(replacement)}
          title={t("flows_chat_replace_title")}
          description={
            canReplace ? t("flows_chat_replace_description") : t("flows_chat_replace_changed")
          }
          confirmLabel={canReplace ? t("flows_chat_replace_confirm") : null}
          cancelLabel={canReplace ? t("flows_chat_keep_answering") : undefined}
          returnFocusRef={answerField}
          onOpenChange={() => {
            if (canReplace) returnFocus.current = "answer";
            setReplacement(undefined);
          }}
          onConfirm={() => {
            if (!replacement || !canReplace) return;
            const { message, draft } = replacement;
            setReplacement(undefined);
            if (message.source === "composer") sendQuestion(message.text, "composer", draft);
            else sendQuestion(message.previous.text, message.previous, draft);
          }}
        />
      )}
      <SidePanel
        reserveLauncherSpace={Boolean(visibleQuestion || references?.answerPreview)}
        panel={panel}
        messages={messages}
        contents={panelContents}
        versionsOf={versionsOf}
        exportOf={exportOf}
        saverOf={saverOf}
        latestActivity={latestActivity}
        layout={layout}
        inColumn={inColumn}
        activity={
          activity && activityMessage && activityForPanel
            ? {
                detail: t("chat_activity_steps", { count: activityForPanel.steps.length }),
                onClose: closeActivity,
                body: (
                  <ActivityPanelBody
                    messageId={activityMessage.id}
                    activity={activityForPanel}
                    durations={timings.durations(activityMessage.id)}
                    sessionId={sessionId}
                    tab={activity.tab}
                    onTabChange={(tab) => onActivityChange({ ...activity, tab, source: null })}
                    focusSource={activity.source}
                    claimFocus={claimActivityFocus}
                    debug={
                      debugAvailable && sessionId !== null
                        ? {
                            sessionId,
                            onSelectTurn: (messageId) =>
                              onActivityChange({ messageId, tab: "debug", source: null })
                          }
                        : null
                    }
                  />
                )
              }
            : null
        }
      >
        {({ sheetOver }) => (
          <ConversationLayout
            className="min-w-0 flex-1"
            followKey={`${messages.filter((message) => message.role === "user").length}:${pendingQuestion || queuedQuestion ? "pending" : ""}`}
            sheetOver={sheetOver}
            sheetOpener={activityTrigger}
            overlay={
              visibleQuestion && (
                <QuestionPrompt
                  key={`${visibleQuestion.messageId}:${visibleQuestion.toolCallId}`}
                  question={visibleQuestion}
                  answerRef={answerField}
                  unavailable={unavailable ?? offline}
                  answerHint={answerContext?.hint}
                  readOnly={answerContext?.readOnly}
                  plainText={references?.plainText}
                  draft={currentAnswer}
                  onChange={setAnswerDraft}
                  retry={
                    retryInCard
                      ? {
                          text: retryInCard.text,
                          hint: answerTooLong
                            ? t(
                                retryInAsk(retryInCard)
                                  ? "flows_chat_retry_shorten_ask"
                                  : "chat_context_shorten_answer"
                              )
                            : retryInAsk(retryInCard)
                              ? t("flows_chat_retry_ask")
                              : undefined,
                          send: () => sendQuestion(retryInCard.text, retryInCard)
                        }
                      : undefined
                  }
                  onAnswer={(text) => {
                    if (currentAnswer)
                      sendQuestion(text, { card: visibleQuestion, draft: currentAnswer });
                  }}
                  onDismiss={() => dockInputRef.current?.focus()}
                />
              )
            }
            composer={
              <div ref={dockElement} className="mx-auto w-full max-w-[680px]">
                {decisionBar ? (
                  <ToolDecisionBar data={decisionBar} assistantName={partnerName} />
                ) : (
                  <Composer {...composerProps} inputRef={dockInputRef} />
                )}
              </div>
            }
          >
            {groupChatNotice}
            {/* The conversation is a section of the page under its h1: the headings in an answer start
                at h3 (markdown-components.tsx), so this is the h2 between them (1.3.1, 2.4.6). */}
            <h2 className="sr-only">{t("chat_conversation_label")}</h2>
            <ChatMessageList
              ref={quietLog}
              aria-label={t("chat_conversation_label")}
              gap={6}
              isStreaming={busy}
              className="focus-visible:outline-ring rounded-ax-container mx-auto w-full max-w-[712px] focus-visible:outline-2 focus-visible:-outline-offset-2"
            >
              {messages.map((message, messageIndex) => {
                const streaming = busy && messageIndex === messages.length - 1;
                return (
                  <ConversationMessage
                    key={message.id}
                    sessionId={sessionId}
                    message={message}
                    assistant={assistantIdentity}
                    isStreaming={streaming}
                    showResponseLabel={
                      partner.type === "group-chat"
                        ? (partner.showResponseLabel ?? false)
                        : undefined
                    }
                    // Only the answer being written shows who is answering.
                    liveAnswering={streaming ? liveAnswering : null}
                    knowledge={partner.knowledge}
                    durations={timings.durations(message.id)}
                    activityExpanded={activity?.messageId === message.id}
                    onToggleActivity={toggleActivity}
                    canDebug={debugAvailable && sessionId !== null}
                    conversationFiles={allFiles}
                    documents={documents.documents}
                    draft={streaming ? liveDraft : null}
                    references={references}
                    previousMessage={
                      references?.answerPreview ? messages[messageIndex - 1] : undefined
                    }
                    toolCards={toolCards}
                    showQuestion={messageIndex < messages.length - 1}
                  />
                );
              })}
              {pendingQuestion && (
                <PendingQuestion
                  text={pendingQuestion.text}
                  references={references}
                  uploads={pendingUploads}
                  conversationFiles={allFiles}
                />
              )}
              {queuedQuestion && (
                <PendingQuestion
                  text={queuedQuestion.text}
                  references={references}
                  uploads={queuedUploads}
                  conversationFiles={allFiles}
                />
              )}
              {(status === "submitted" || pendingQuestion || queuedQuestion) && (
                <PendingAnswer
                  assistant={assistantIdentity}
                  status={
                    pendingQuestion
                      ? t("uploading_attachments_progress", {
                          done: pendingDone,
                          total: pendingUploads.length
                        })
                      : queuedQuestion
                        ? t("chat_saving_settings")
                        : undefined
                  }
                />
              )}
              {errorNotice}
            </ChatMessageList>
          </ConversationLayout>
        )}
      </SidePanel>
      {fileInputElement}
    </ToolApprovalsContext>
  );
}
