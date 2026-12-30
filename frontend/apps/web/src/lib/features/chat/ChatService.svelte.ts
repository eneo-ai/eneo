import { browser } from "$app/environment";
import { splitPendingInref } from "./inrefBuffer";
import { PAGINATION } from "$lib/core/constants";
import { getAnswerFailureMessage, toastError } from "$lib/core/errors";
import { createAsyncState } from "$lib/core/helpers/createAsyncState.svelte";
import { createClassContext } from "$lib/core/helpers/createClassContext";
import { m } from "$lib/paraglide/messages";
import { selectEffectiveChatModel } from "$lib/features/chat/selectEffectiveChatModel";
import {
  type ConversationSparse,
  type Assistant,
  type Conversation,
  type GroupChat,
  type Eneo,
  type Paginated,
  type UploadedFile,
  type ConversationMessage,
  type ChatTurnDiagnostics,
  EneoError,
  type ConversationTools,
  type SSE
} from "@eneo/eneo-js";
import { marked } from "marked";
import { SvelteMap, SvelteSet } from "svelte/reactivity";
import { onDestroy, untrack } from "svelte";
import type { Readable } from "svelte/store";
import type { Attachment } from "$lib/features/attachments/AttachmentManager";
import type { CapabilityPurpose } from "$lib/features/mcp/capabilities";
import { documentDraft, type DocumentDraft } from "./documentDraft";
import { conversationDocuments } from "./documentVersions";
import { readPartialArguments, readPartialStringArguments } from "./partialToolArguments";
import { awaitingToolCalls } from "./consultationApproval";

export type PendingToolApproval = {
  approvalId: string;
  tools: SSE.ToolApprovalRequired["tools"];
};

/** An attachment of a sent message that is still on its way to the server. */
export type PendingUpload = {
  id: string;
  name: string;
  size: number;
  mimetype: string;
  status: Attachment["status"];
  progress: number;
};

/**
 * Attachments a message was sent with before all of them had finished
 * uploading. The message waits in the conversation, mirroring their progress,
 * and the request is issued once `ready` resolves.
 */
export type PendingAttachments = {
  ids: string[];
  subscribe: Readable<Attachment[]>["subscribe"];
  ready: () => Promise<UploadedFile[]>;
};

/** A conversation message, plus the uploads it may still be waiting for. */
export type PendingMessage = ConversationMessage & { pending_uploads?: PendingUpload[] };

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.message.includes("aborted"))
  );
}

/** A send that ended because its attachments never became ready; the
 * attachment manager has already told the user why. */
function isUploadsNotReady(error: unknown): boolean {
  return error instanceof Error && error.name === "UploadsNotReadyError";
}

/** A tool call as the document features read it, streamed or from history. */
type DocumentToolCall = {
  tool_call_id?: string | null;
  purpose?: string | null;
  approved?: boolean | null;
  result_status?: string | null;
  arguments?: Record<string, unknown> | null;
  generated_file_ids?: string[] | null;
};

export type { DocumentDraft } from "./documentDraft";

/** A tool call's stored result, fetched on demand. */
export type ToolCallOutcome = {
  result: string | null;
  /** The result's MCP `structuredContent`; kept only for calls that have a view. */
  structuredContent: Record<string, unknown> | null;
  isError: boolean;
};

export type ChatPartner = GroupChat | Assistant;
type SparseCompletionModel = NonNullable<Assistant["completion_model"]>;

export class ChatService {
  #chatPartner = $state<ChatPartner>() as ChatPartner; // Needs typecast to get rid of undefined
  partner = $derived(this.#chatPartner);
  hasCompletionModel = $derived.by(() => {
    const partner = this.#chatPartner;
    if (!partner) return false;
    if ("completion_model" in partner) return this.#partnerEffectiveModel() !== undefined;
    return "tools" in partner && partner.tools?.assistants?.length > 0;
  });
  #eneo: Eneo;
  #toolCallResultCache = new SvelteMap<string, Promise<ToolCallOutcome>>();
  currentConversation = $state<Conversation>(emptyConversation());
  loadedConversations = $state<ConversationSparse[]>([]);
  /** How many more the server has than are loaded. */
  #notLoaded = $state(0);
  totalConversations = $derived(this.loadedConversations.length + this.#notLoaded);
  /** The page URL named a conversation that no longer exists; the chat stays usable for a new one. */
  missingConversation = $state(false);
  /** The conversation to open when it arrives, unless the view has gone on to something else. */
  #opening: { id: string } | null = null;
  #nextCursor = $state<string | null>(null);
  /** The first page lacks what is new, or may do so: the list could not be read again. */
  #historyOutdated = $state(false);
  hasMoreConversations = $derived(this.#nextCursor !== null || this.#historyOutdated);
  /** The next page of the list has been asked for. */
  loadingMoreConversations = $state(false);
  #historyVersion = 0; // a new list makes the answers to earlier requests out of date
  #historyChanges = 0; // conversations with the partner that are deleted or renamed here
  #deleting = new SvelteSet<string>();
  #historyReload: Promise<unknown> | null = null;

  debugPanelOpen = $state(false);
  #pendingDiagnosticsMessageIds = $state<string[]>([]);
  #failedDiagnosticsRefreshSessionId = $state<string | null>(null);
  #activeDiagnosticsStreamGeneration: number | null = null;
  pendingDiagnosticsMessageIds = $derived([...this.#pendingDiagnosticsMessageIds]);
  pendingDiagnosticsRefreshFailed = $derived(
    this.#failedDiagnosticsRefreshSessionId === this.currentConversation.id &&
      this.#pendingDiagnosticsMessageIds.length > 0
  );

  // Tool approval state
  pendingToolApproval = $state<PendingToolApproval | null>(null);

  // Context-window usage for the final provider request in the most recent
  // turn. Skill activation and tool rounds can issue additional requests; their
  // cumulative usage belongs to cost reporting, not to this headroom snapshot.
  lockedInputTokens = $state<number>(0);
  lockedOutputTokens = $state<number>(0);
  // Subset of lockedInputTokens owned by the Skill runtime. It is displayed as
  // a breakdown only and must never be added to contextTokens again.
  lockedSkillTokens = $state<number>(0);

  // Assistant baseline applies only before the first turn of a bare assistant
  // chat. Once a conversation exists, the provider's prompt_tokens for the last
  // turn already include prompt + persistent attachments.
  assistantPromptTokens = $state<number>(0);
  assistantAttachmentTokens = $state<number>(0);
  // Subset of assistantPromptTokens for the initial assistant baseline.
  assistantSkillTokens = $state<number>(0);
  assistantBaselineTokens = $derived(this.assistantPromptTokens + this.assistantAttachmentTokens);
  contextTokens = $derived(
    this.assistantBaselineTokens + this.lockedInputTokens + this.lockedOutputTokens
  );

  // Cumulative tokens billed over the entire conversation. Each turn re-sends
  // the full prompt (system + RAG + history), so per-message prompt_tokens
  // already include everything sent that turn; summing across messages gives
  // the true running spend, which grows roughly linearly with turn count even
  // when the per-turn snapshot looks flat. This is the cost-side view that
  // complements the headroom-side view shown on the bar itself.
  cumulativeTokens = $derived.by(() => {
    const messages = this.currentConversation?.messages;
    if (!messages?.length) return 0;
    let total = 0;
    for (const msg of messages) {
      total += msg.num_tokens_question ?? 0;
      total += msg.num_tokens_answer ?? 0;
    }
    return total;
  });
  // The files each tool call of the streamed answer produced. History records
  // them on the call itself (`generated_file_ids`); a live answer learns them
  // from its file events.
  #liveFileIdsByCall = new SvelteMap<string, string[]>();
  // The arguments of the calls the model is writing right now: the raw JSON
  // text so far, and the string values that can already be read from it.
  #argumentText = new SvelteMap<string, string>();
  #partialArguments = new SvelteMap<string, Record<string, string>>();
  // Calls whose tool has an interactive view. The view is handed the whole
  // of the arguments so far, nested values included, so those are read too.
  // eslint-disable-next-line svelte/prefer-svelte-reactivity -- only decides what is parsed
  #viewCallIds = new Set<string>();
  #partialInputs = new SvelteMap<string, Record<string, unknown>>();

  /** The files a tool call produced, in a streamed answer or one from history. */
  generatedFileIdsOf(call: DocumentToolCall): string[] {
    return [
      // eslint-disable-next-line svelte/prefer-svelte-reactivity -- transient deduplication, not stored reactive state
      ...new Set([
        ...(call.generated_file_ids ?? []),
        ...(call.tool_call_id ? (this.#liveFileIdsByCall.get(call.tool_call_id) ?? []) : [])
      ])
    ];
  }

  /** The arguments of a call with a view that is still being written, as far as they go. */
  partialInputOf(toolCallId: string): Record<string, unknown> | undefined {
    return (
      this.#partialInputs.get(toolCallId) ??
      readPartialArguments(this.#argumentText.get(toolCallId) ?? "")
    );
  }

  #noteViewCalls(tools: Array<{ tool_call_id?: string | null; app_view?: unknown }>) {
    for (const tool of tools) {
      if (tool.tool_call_id && tool.app_view) this.#viewCallIds.add(tool.tool_call_id);
    }
  }

  /** String arguments of a call that is still being written, as far as they go. */
  partialArgumentsOf(toolCallId: string | null | undefined): Record<string, string> | undefined {
    return toolCallId ? this.#partialArguments.get(toolCallId) : undefined;
  }

  /** The documents the assistant created in this conversation, each with its versions. */
  documents = $derived.by(() =>
    conversationDocuments(this.currentConversation?.messages ?? [], (call) =>
      this.generatedFileIdsOf(call)
    )
  );

  /**
   * A version a reader saved of a document joins the answer that holds the
   * version it was edited from, as the backend has stored it, so the
   * documents and their versions update without reloading the conversation.
   */
  addGeneratedFile(file: ConversationMessage["generated_files"][number]) {
    const messages = this.currentConversation.messages ?? [];
    const holder =
      messages.find((message) =>
        message.generated_files?.some((other) => other.id === file.revises_file_id)
      ) ?? messages.at(-1);
    if (!holder || holder.generated_files?.some((other) => other.id === file.id)) return;
    holder.generated_files = [...(holder.generated_files ?? []), file];
  }

  /** Actual text/sheets as they arrive, with a visible preparation state from call start. */
  get writingDocument(): DocumentDraft | null {
    if (!this.askQuestion.isLoading) return null;
    const message = this.currentConversation?.messages?.at(-1) as
      { mcp_tool_calls?: DocumentToolCall[] } | undefined;
    for (const call of message?.mcp_tool_calls?.toReversed() ?? []) {
      if (call.purpose !== "file_creation" || !call.tool_call_id) continue;
      const streamed = this.#argumentText.get(call.tool_call_id);
      // Complete call metadata may arrive after the final argument delta, or
      // without all deltas being delivered. It is authoritative once present;
      // an earlier partial buffer must not hide its title or document body.
      const args = {
        ...(streamed ? readPartialArguments(streamed) : {}),
        ...call.arguments
      };
      const draft = documentDraft(call, args, this.generatedFileIdsOf(call).length > 0);
      if (draft) return draft;
    }
    return null;
  }

  turnCount = $derived(this.currentConversation?.messages?.length ?? 0);
  averageTokensPerTurn = $derived(
    this.turnCount > 0 ? Math.round(this.cumulativeTokens / this.turnCount) : 0
  );

  // Forward-looking estimate from the backend preflight endpoint. Set by the
  // input component as the user types (debounced). Cleared on send and on
  // conversation/partner switch. The total tokens this pending message will
  // add equals `pendingInputTokens + pendingFileTokens`.
  pendingInputTokens = $state<number>(0);
  pendingFileTokens = $state<number>(0);
  pendingModelName = $state<string>("");
  pendingContextWindow = $state<number>(0);
  #preflightDebounce: ReturnType<typeof setTimeout> | null = null;
  #preflightGen = 0;
  // Resolution order for the active model's context window:
  //   1. preflight (server-resolved current model, set while composing)
  //   2. for a single assistant, the partner's own model — it is global and
  //      authoritative for the next turn, so it must win over history (opening
  //      an old conversation must reflect the model that will actually answer,
  //      i.e. what the picker shows, not whatever model answered last time)
  //   3. the most recent message's model — only meaningful for group chats,
  //      where the active model varies per turn
  contextLimit = $derived<number>(
    this.pendingContextWindow ||
      this.#partnerModelTokenLimit() ||
      this.#latestMessageTokenLimit() ||
      0
  );

  // The name of the model that will answer the next turn. Single source of
  // truth for any "active model" label (e.g. the context bar) so it can never
  // disagree with contextLimit — same precedence: live preflight, then the
  // single assistant's own (global) model, then the latest message's model
  // for group chats where the active model varies per turn.
  activeModelName = $derived<string>(
    this.pendingModelName || this.#partnerModelName() || this.#latestMessageModelName() || ""
  );

  // Advisory signal that the locally estimated next request may overflow.
  // The composer does not block on this; provider tokenization is authoritative.
  willExceedContext = $derived<boolean>(
    this.contextLimit > 0 &&
      this.contextTokens + this.pendingInputTokens + this.pendingFileTokens > this.contextLimit
  );

  // The current partner's effective model — set only for single assistants
  // (group chats carry no single model, so this is undefined and the caller
  // falls back to the latest-message model). Mirrors backend governance
  // resolution: keep an allowed current model, otherwise use policy default,
  // then the first allowed model.
  #partnerEffectiveModel(): SparseCompletionModel | undefined {
    const partner = this.#chatPartner;
    if (!partner || !("completion_model" in partner)) return undefined;

    return selectEffectiveChatModel(partner.completion_model, partner.effective_config);
  }

  #partnerModelTokenLimit(): number | undefined {
    return this.#partnerEffectiveModel()?.token_limit ?? undefined;
  }

  #partnerModelName(): string | undefined {
    return this.#partnerEffectiveModel()?.name ?? undefined;
  }

  #canRequestAssistantBaseline(
    partner: ChatPartner | undefined = this.#chatPartner,
    conversation: Conversation = this.currentConversation
  ): boolean {
    if (conversation.id) return false;
    if (!partner || !("completion_model" in partner)) return false;

    return (
      selectEffectiveChatModel(partner.completion_model, partner.effective_config) !== undefined
    );
  }

  #latestMessageTokenLimit(): number | undefined {
    const messages = this.currentConversation?.messages;
    if (!messages?.length) return undefined;
    for (let i = messages.length - 1; i >= 0; i--) {
      const limit = messages[i].completion_model?.token_limit;
      if (limit) return limit;
    }
    return undefined;
  }

  #latestMessageModelName(): string | undefined {
    const messages = this.currentConversation?.messages;
    if (!messages?.length) return undefined;
    for (let i = messages.length - 1; i >= 0; i--) {
      const name = messages[i].completion_model?.name;
      if (name) return name;
    }
    return undefined;
  }

  // Streaming buffer for smoother text rendering (rAF-based for frame alignment)
  #streamBuffer = "";
  // Reasoning deltas share the same frame-aligned flush loop as answer text —
  // thinking-heavy models emit hundreds of deltas/sec, so appending each one
  // straight to reactive state would re-render the trace per token.
  #reasoningBuffer = "";
  #streamAnimationFrame: number | null = null;
  #lastFlushTime = 0;
  #streamRef: ConversationMessage | null = null;
  #streamFlushInterval = 33; // ~30fps target, imperceptible delay but smoother rendering
  #streamGen = 0;
  // The request of the answer being written. Leaving its conversation ends it:
  // an answer that only streams a tool call (a document being written) sends
  // no text for a long while, and would otherwise run on unseen.
  #streamAbort: AbortController | null = null;
  #producerFlushThreshold = 2048; // Safety flush for background tabs or fast streams

  // Off for the widget, which reports a broken-off answer itself; the
  // signed-in chat writes the failure into the answer.
  #inlineStreamErrors = true;

  constructor(data: Parameters<typeof this.init>[0] & { inlineStreamErrors?: boolean }) {
    this.#eneo = data.eneo;
    this.#inlineStreamErrors = data.inlineStreamErrors ?? true;
    this.init(data);
  }

  init(data: {
    eneo: Eneo;
    chatPartner: ChatPartner;
    initialConversation?: Conversation | null;
    testDraftSpecialists?: boolean;
    initialHistory?: Paginated<ConversationSparse>;
    missingConversation?: boolean;
  }) {
    // Page effects track their data argument, not the chat state read while
    // applying it. Sending a message must not reapply the initial conversation.
    untrack(() => {
      this.#resetConversationDiagnostics();
      this.#chatPartner = data.chatPartner;

      this.#startNewHistory();
      this.#historyReload = null;
      this.#historyOutdated = false;
      this.loadedConversations = data.initialHistory?.items ?? [];
      this.#countNotLoaded(data.initialHistory?.total_count ?? 0);
      this.#nextCursor = data.initialHistory?.next_cursor ?? null;

      this.#opening = null;
      this.currentConversation = data.initialConversation ?? {
        ...emptyConversation(),
        test_draft_specialists: data.testDraftSpecialists ?? false
      };
      this.missingConversation = data.missingConversation ?? false;
      if (data.initialConversation) {
        this.#seedLockedFromHistory();
      } else {
        this.#resetLocked();
      }
      this.#clearPreflight();
    });
  }

  /**
   * Set by the conversation's view: holds a change of conversation back while
   * something in the open one would be lost by it (unsaved edits to a
   * document), until the reader has decided.
   */
  leaveGuard: ((leave: () => void) => void) | null = null;

  /**
   * Runs `leave`, which opens another conversation in place of this one, once
   * this one may be left. For a change the reader asks for; one that has
   * already happened elsewhere (a deleted conversation, another page) does
   * not wait.
   */
  whenLeavable(leave: () => void) {
    if (this.leaveGuard) this.leaveGuard(leave);
    else leave();
  }

  get hasDelegatedTools() {
    const partner = this.partner;
    return (
      partner?.type !== "group-chat" &&
      !!partner?.specialists?.some(
        (link) =>
          !link.is_help_assistant &&
          (link.available_in_chat || this.currentConversation.test_draft_specialists)
      )
    );
  }

  newConversation() {
    this.#opening = null;
    this.#showNewConversation();
  }

  #showNewConversation() {
    this.#resetConversationDiagnostics();
    this.currentConversation = emptyConversation();
    this.missingConversation = false;
    this.#resetLocked();
    this.#clearPreflight();
  }

  setDebugPanelOpen(open: boolean) {
    this.debugPanelOpen = open;
    if (open && !this.askQuestion.isLoading) {
      void this.#confirmPendingDiagnosticsMessages();
    }
  }

  async getTurnDiagnostics(sessionId: string, messageId: string): Promise<ChatTurnDiagnostics> {
    return await this.#eneo.conversations.getTurnDiagnostics({ sessionId, messageId });
  }

  async retryPendingDiagnosticsMetadata() {
    await this.#confirmPendingDiagnosticsMessages();
  }

  async getToolCallResult(toolCallId: string): Promise<string | null> {
    return (await this.getToolCallOutcome(toolCallId)).result;
  }

  /** A tool call's stored result: its text, and what an MCP App view renders from. */
  async getToolCallOutcome(toolCallId: string): Promise<ToolCallOutcome> {
    const sessionId = this.currentConversation.id;
    if (!sessionId) {
      throw new Error("Cannot load a tool result without an active conversation");
    }

    const cacheKey = `${sessionId}:${toolCallId}`;
    const cached = this.#toolCallResultCache.get(cacheKey);
    if (cached) return cached;

    const request = this.#eneo.conversations
      .getToolCallResult({ sessionId, toolCallId })
      .then((response) => ({
        result: response.result ?? null,
        structuredContent: response.structured_content ?? null,
        isError: response.is_error ?? false
      }))
      .catch((error) => {
        this.#toolCallResultCache.delete(cacheKey);
        throw error;
      });
    this.#toolCallResultCache.set(cacheKey, request);
    return request;
  }

  /**
   * Text an interactive tool view offers as the reader's next message. It is
   * put in the composer and nothing is sent: the reader decides.
   */
  composerSuggestion = $state<string | null>(null);

  /**
   * Run a tool for the interactive view of an earlier tool call. The tool
   * runs on the view's own server; the result is for the view and does not
   * become part of the conversation.
   */
  async callToolFromView(params: {
    toolCallId: string;
    viewId: string;
    name: string;
    arguments: Record<string, unknown>;
  }) {
    const sessionId = this.currentConversation.id;
    if (!sessionId) {
      throw new Error("Cannot call a tool without an active conversation");
    }
    return this.#eneo.conversations.callToolFromView({ sessionId, ...params });
  }

  #seedLockedFromHistory() {
    const messages = this.currentConversation?.messages;
    if (!messages?.length) {
      this.#resetLocked();
      return;
    }
    // Caveat: messages persisted before token measurement was added report
    // 0 here (backend stores NOT NULL int, no way to distinguish 0 from
    // "unmeasured"). Loading an old conversation will underreport actual
    // context fill — fixed when the user sends their next message and we
    // receive a fresh token_usage SSE event.
    const last = messages[messages.length - 1];
    this.lockedInputTokens = last.context_prompt_tokens ?? last.num_tokens_question ?? 0;
    this.lockedOutputTokens = last.context_completion_tokens ?? last.num_tokens_answer ?? 0;
    this.lockedSkillTokens = last.skill_context_tokens ?? 0;
  }

  #resetLocked() {
    this.lockedInputTokens = 0;
    this.lockedOutputTokens = 0;
    this.lockedSkillTokens = 0;
  }

  #clearPreflight(clearAssistantBaseline = true) {
    this.#preflightGen += 1;
    if (this.#preflightDebounce) {
      clearTimeout(this.#preflightDebounce);
      this.#preflightDebounce = null;
    }
    if (clearAssistantBaseline) {
      this.assistantPromptTokens = 0;
      this.assistantAttachmentTokens = 0;
      this.assistantSkillTokens = 0;
    }
    this.pendingInputTokens = 0;
    this.pendingFileTokens = 0;
    this.pendingModelName = "";
    this.pendingContextWindow = 0;
  }

  /**
   * Estimate the token cost of the pending message. Debounced to avoid
   * spamming the backend on every keystroke. Race-safe via generation
   * counter — only the latest in-flight call wins.
   */
  requestPreflight(question: string, fileIds: string[], tools?: ConversationTools, delayMs = 400) {
    // Preflight estimates the NEXT send. While a stream is running it has
    // nothing to estimate — and on the first turn it would zero the assistant
    // baseline (the session now exists) before the real token_usage event
    // arrives, making the bar dip to just the typed-input estimate.
    if (this.askQuestion.isLoading) return;
    if (this.#preflightDebounce) {
      clearTimeout(this.#preflightDebounce);
    }

    const canRequestAssistantBaseline =
      !tools && this.#canRequestAssistantBaseline(this.#chatPartner, this.currentConversation);

    if (!question && fileIds.length === 0 && !canRequestAssistantBaseline) {
      this.#clearPreflight();
      return;
    }

    const gen = ++this.#preflightGen;
    const partnerAtStart = this.#chatPartner;
    const conversationAtStart = this.currentConversation;

    this.#preflightDebounce = setTimeout(async () => {
      try {
        const res = await this.#eneo.conversations.preflight({
          chatPartner: partnerAtStart,
          conversation: conversationAtStart.id ? { id: conversationAtStart.id } : undefined,
          question,
          files: fileIds.map((id) => ({ id })),
          tools
        });

        // Discard if a newer request started or the user switched context
        if (gen !== this.#preflightGen) return;
        if (this.#chatPartner !== partnerAtStart) return;
        if (this.currentConversation.id !== conversationAtStart.id) return;

        this.pendingInputTokens = res.input_tokens;
        this.pendingFileTokens = res.file_tokens;
        if (this.#canRequestAssistantBaseline(partnerAtStart, conversationAtStart)) {
          this.assistantPromptTokens = res.prompt_tokens ?? 0;
          this.assistantAttachmentTokens = res.assistant_attachment_tokens ?? 0;
          this.assistantSkillTokens = res.skill_context_tokens ?? 0;
        } else {
          this.assistantPromptTokens = 0;
          this.assistantAttachmentTokens = 0;
          this.assistantSkillTokens = 0;
        }
        this.pendingModelName = res.model_name;
        this.pendingContextWindow = res.context_window;
      } catch {
        // Silent failure — preflight is best-effort, not a blocker
        if (gen === this.#preflightGen) {
          this.assistantPromptTokens = 0;
          this.assistantAttachmentTokens = 0;
          this.assistantSkillTokens = 0;
          this.pendingInputTokens = 0;
          this.pendingFileTokens = 0;
          this.pendingModelName = "";
          this.pendingContextWindow = 0;
        }
      }
    }, delayMs);
  }

  // RAF-based flush loop for smooth frame-aligned rendering
  #flushLoop = (timestamp: number) => {
    if (!this.#streamRef) return;

    const elapsed = timestamp - this.#lastFlushTime;

    // Flush answer and reasoning together when enough time has passed
    if (elapsed >= this.#streamFlushInterval && (this.#streamBuffer || this.#reasoningBuffer)) {
      if (this.#streamBuffer) {
        this.#streamRef.answer += this.#streamBuffer;
        this.#streamBuffer = "";
      }
      if (this.#reasoningBuffer) {
        this.#appendReasoning(this.#streamRef, this.#reasoningBuffer);
        this.#reasoningBuffer = "";
      }
      this.#lastFlushTime = timestamp;
    }

    // Continue the loop if we still have an active stream
    if (this.#streamRef) {
      this.#streamAnimationFrame = requestAnimationFrame(this.#flushLoop);
    }
  };

  #appendReasoning(ref: ConversationMessage, text: string) {
    // `reasoning` is a runtime-only streaming property on the message.
    (ref as { reasoning?: string }).reasoning =
      ((ref as { reasoning?: string }).reasoning ?? "") + text;
  }

  // Start the buffering loop for a message
  #startStreamBuffering(ref: ConversationMessage) {
    // If already streaming to this ref, just return
    if (this.#streamRef === ref) return;

    this.#streamRef = ref;
    this.#lastFlushTime = performance.now();

    // Cancel any existing loop
    if (this.#streamAnimationFrame) {
      cancelAnimationFrame(this.#streamAnimationFrame);
    }

    this.#streamAnimationFrame = requestAnimationFrame(this.#flushLoop);
  }

  // Force flush any remaining buffer (call when stream ends)
  #finalizeStream() {
    if (this.#streamAnimationFrame) {
      cancelAnimationFrame(this.#streamAnimationFrame);
      this.#streamAnimationFrame = null;
    }

    // Flush any remaining content
    if (this.#streamRef) {
      if (this.#streamBuffer) {
        this.#streamRef.answer += this.#streamBuffer;
        this.#streamBuffer = "";
      }
      if (this.#reasoningBuffer) {
        this.#appendReasoning(this.#streamRef, this.#reasoningBuffer);
        this.#reasoningBuffer = "";
      }
    }

    this.#streamRef = null;
  }

  #startNewHistory() {
    this.#historyVersion++;
    this.loadingMoreConversations = false;
  }

  /**
   * Reads the list from the start, or the page after what is shown. False when
   * another list has taken its place meanwhile.
   */
  async #readHistory(
    from: "start" | "next",
    limit: number = PAGINATION.PAGE_SIZE
  ): Promise<boolean> {
    const version = this.#historyVersion;
    let response;
    let changes;
    // An answer from before a conversation was deleted or renamed would undo that
    // in the list, so it is asked for again.
    do {
      changes = this.#historyChanges;
      response = await this.#eneo.conversations.list({
        chatPartner: this.#chatPartner,
        pagination: {
          limit,
          cursor: from === "next" ? (this.#nextCursor ?? undefined) : undefined
        }
      });
      if (version !== this.#historyVersion) return false;
    } while (changes !== this.#historyChanges);

    const shown = from === "next" ? this.loadedConversations : [];
    const deletingShown = shown.some(({ id }) => this.#deleting.has(id));
    // A shorter list can leave deleted rows in the part we kept. Recheck that
    // part too if the end came early or the count fell without a local deletion.
    if (
      from === "next" &&
      (!response.next_cursor || (!deletingShown && response.total_count < this.totalConversations))
    ) {
      return this.#readHistory("start", shown.length + limit);
    }

    // Pages meet at a time, so conversations from the same moment can be on both.
    const added = response.items.filter(({ id }) => !shown.some((known) => known.id === id));
    this.loadedConversations = [...shown, ...added];
    this.#nextCursor = response.next_cursor ?? null;
    if (deletingShown) {
      // The server may already have removed a row we kept from an earlier page.
      // Count its removal only when it leaves the list.
      this.#notLoaded = Math.max(0, this.#notLoaded - added.length);
    } else {
      this.#countNotLoaded(response.total_count);
    }
    this.#historyOutdated = !this.#nextCursor && this.#notLoaded > 0;
    return true;
  }

  /** One that has been deleted can still be shown when the server no longer counts it. */
  #countNotLoaded(onServer: number) {
    this.#notLoaded = Math.max(0, onServer - this.loadedConversations.length);
  }

  /**
   * Adds the next page to the list, one at a time: two at once would be the same page.
   * True when the list has been read.
   */
  async loadMoreConversations(): Promise<boolean> {
    if (this.loadingMoreConversations) return false;
    this.loadingMoreConversations = true;
    const version = this.#historyVersion;
    try {
      // The next page follows from the list that a reload under way puts in place.
      await this.#historyReload;
      if (version !== this.#historyVersion) return false;
      if (!this.hasMoreConversations) return true;
      if (this.#historyOutdated || this.#notLoaded <= PAGINATION.PAGE_SIZE) {
        // Read the expected last page together with the earlier ones. A new row and
        // a deletion can cancel out in the total while changing which rows belong.
        const shown = this.loadedConversations.length;
        return await this.#readHistory("start", shown + PAGINATION.PAGE_SIZE);
      }
      return await this.#readHistory("next");
    } catch (error) {
      console.error("Error loading more of the history", error);
      if (version === this.#historyVersion) toastError(error);
      return false;
    } finally {
      // A new list may already be loading more of its own.
      if (version === this.#historyVersion) this.loadingMoreConversations = false;
    }
  }

  /**
   * Reads as many as are shown, so that the list does not get shorter under its reader.
   * Nobody asked for this, so a failure is not reported: loading more tries again.
   */
  async reloadHistory() {
    this.#startNewHistory();
    const version = this.#historyVersion;
    const limit = Math.max(PAGINATION.PAGE_SIZE, this.loadedConversations.length);
    this.#historyReload = this.#readHistory("start", limit).catch((error) => {
      console.error("Error reading the history again", error);
      if (version === this.#historyVersion) this.#historyOutdated = true;
    });
    await this.#historyReload;
  }

  /** Throws when the conversation is not deleted. */
  async deleteConversation(conversation: { id: string }) {
    const { id: partnerId } = this.#chatPartner;
    this.#deleting.add(conversation.id);
    try {
      await this.#eneo.conversations.delete(conversation);
    } finally {
      this.#deleting.delete(conversation.id);
    }
    if (partnerId === this.#chatPartner.id) this.#historyChanges++;

    this.loadedConversations = this.loadedConversations.filter(({ id }) => id !== conversation.id);

    if (this.#opening?.id === conversation.id) this.#opening = null;
    // Another one that has been chosen meanwhile still opens in its place.
    if (this.currentConversation?.id === conversation.id) this.#showNewConversation();
  }

  async renameConversation(conversation: { id: string }, name: string) {
    const trimmed = (name ?? "").trim();
    if (!trimmed) return;

    const { id: partnerId } = this.#chatPartner;
    await this.#eneo.conversations.rename(conversation, { name: trimmed });
    if (partnerId === this.#chatPartner.id) this.#historyChanges++;

    this.loadedConversations = this.loadedConversations.map((c) =>
      c.id === conversation.id ? { ...c, name: trimmed } : c
    );

    if (this.currentConversation?.id === conversation.id) {
      this.currentConversation.name = trimmed;
    }
  }

  /**
   * Load a conversation into the view. Returns nothing, and leaves the view alone,
   * when something else was opened or asked before it arrived. Failures are toasted
   * and swallowed for the signed-in app; callers that must react to a gone session
   * (the widget restoring one from storage) pass `rethrow`.
   */
  async loadConversation(conversation: { id: string }, options?: { rethrow?: boolean }) {
    const opening = (this.#opening = { id: conversation.id });
    try {
      const loaded = await this.#eneo.conversations.get(conversation);
      if (this.#opening !== opening) return;
      this.#resetConversationDiagnostics();
      this.currentConversation = loaded;
      this.missingConversation = false;
      this.#seedLockedFromHistory();
      this.#clearPreflight();
      return loaded;
    } catch (e) {
      if (this.#opening !== opening) return;
      if (options?.rethrow) throw e;
      toastError(e);
      console.error(e);
    }
  }

  /**
   * What is on its way opens no conversation and adds none to the list any more,
   * and does not say that it failed.
   */
  letGo() {
    this.#opening = null;
    this.#startNewHistory();
  }

  changeChatPartner(newPartner: ChatPartner) {
    // Compare by id, not object identity: switching the personal assistant's
    // model replaces the partner object but keeps the same id, and that must
    // not wipe the open conversation — the model is global, so a switch just
    // changes which model answers the next turn. A different id is a genuine
    // partner switch and resets. (Comparing the $state proxy with !== also
    // trips Svelte's state_proxy_equality_mismatch warning.)
    const current = this.#chatPartner;
    const partnerChanged = current?.id !== newPartner?.id;
    if (
      !partnerChanged &&
      partnerRuntimeSignature(current) === partnerRuntimeSignature(newPartner)
    ) {
      return;
    }
    if (partnerChanged) {
      this.newConversation();
    }
    this.#chatPartner = newPartner;

    if (partnerChanged) {
      this.reloadHistory();
    }
  }

  askQuestion = createAsyncState(
    async (
      question: string,
      attachments?: UploadedFile[] | PendingAttachments,
      tools?: ConversationTools,
      requireToolApproval?: boolean,
      abortController?: AbortController,
      disabledMcpServerIds?: string[]
    ) => {
      // Stop pressed while the send was still waiting its turn.
      if (abortController?.signal.aborted) {
        throw new DOMException("Send cancelled", "AbortError");
      }
      // The question belongs to the conversation that is open, which stays open.
      this.#opening = null;
      // Clear preflight estimate — the message is leaving the input
      this.#clearPreflight(false);
      // End any previous stream loop/buffer
      this.#finalizeStream();
      this.#argumentText.clear();
      this.#partialArguments.clear();
      this.#viewCallIds.clear();
      this.#partialInputs.clear();
      const streamGen = ++this.#streamGen;
      this.#streamAbort = abortController ?? null;
      this.#activeDiagnosticsStreamGeneration = streamGen;
      let inrefBuffer = "";
      const isStale = () => this.#streamGen !== streamGen;
      const partnerId = this.#chatPartner.id;

      // The question joins the conversation at once, before any upload or
      // backend work, so sending never feels stalled. Until the backend has
      // accepted the request (`requestOpened`) the message is only a pending
      // echo and is taken back out should the send fail.
      const pending = attachments && !Array.isArray(attachments) ? attachments : undefined;
      this.currentConversation.messages?.push(
        emptyMessage({ question, files: Array.isArray(attachments) ? attachments : [] })
      );
      const ref: PendingMessage =
        this.currentConversation.messages[this.currentConversation.messages?.length - 1];
      let requestOpened = false;
      let stopMirroringUploads: (() => void) | undefined;

      const flushReceivedContent = () => {
        // Drain both buffers before deciding whether an answer is empty or
        // replacing it with an error. Repeated calls have nothing left to append.
        this.#finalizeStream();
        if (inrefBuffer) {
          ref.answer += inrefBuffer;
          inrefBuffer = "";
        }
      };

      const ensureCurrentSession = (event: { session_id: string }) => {
        if (event.session_id !== this.currentConversation.id) {
          abortController?.abort();
          console.error(`cancelled streaming answer as session ${event.session_id} was changed.`);
          return false;
        }
        return true;
      };

      const mergeToolReferences = (newRefs: Array<{ id: string }> | undefined) => {
        if (!ref || !newRefs?.length) return;
        if (!ref.mcp_tool_references) {
          ref.mcp_tool_references = [];
        }
        // eslint-disable-next-line svelte/prefer-svelte-reactivity
        const seen = new Set(ref.mcp_tool_references.map((r) => r.id));
        for (const newRef of newRefs) {
          if (!seen.has(newRef.id)) {
            seen.add(newRef.id);
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            ref.mcp_tool_references.push(newRef as any);
          }
        }
      };

      try {
        let files: UploadedFile[] = Array.isArray(attachments) ? attachments : [];
        if (pending) {
          // eslint-disable-next-line svelte/prefer-svelte-reactivity
          const sent = new Set(pending.ids);
          stopMirroringUploads = pending.subscribe((list) => {
            if (!ref) return;
            ref.pending_uploads = list
              .filter((attachment) => sent.has(attachment.id))
              .map((attachment) => ({
                id: attachment.id,
                name: attachment.file.name,
                size: attachment.file.size,
                mimetype: attachment.file.type,
                status: attachment.status,
                progress: attachment.progress
              }));
          });
          files = await pending.ready();
          stopMirroringUploads();
          stopMirroringUploads = undefined;
          if (isStale()) throw new DOMException("Send cancelled", "AbortError");
          delete ref.pending_uploads;
          ref.files = files;
        }

        await this.#eneo.conversations.ask({
          question,
          chatPartner: this.#chatPartner,
          conversation: { id: this.currentConversation.id },
          files: files.map((fileRef) => ({ id: fileRef.id })),
          tools,
          abortController,
          requireToolApproval: this.#chatPartner.type !== "group-chat" && requireToolApproval,
          testDraftSpecialists: this.currentConversation.id
            ? undefined
            : this.currentConversation.test_draft_specialists,
          disabledMcpServerIds: disabledMcpServerIds?.filter((id) => !id.startsWith("capability:")),
          disabledCapabilities: disabledMcpServerIds
            ?.filter((id) => id.startsWith("capability:"))
            .map((id) => id.slice("capability:".length)) as CapabilityPurpose[] | undefined,
          callbacks: {
            onOpen: async () => {
              // The backend has taken the question (and persists it before
              // streaming), so from here on the message stays in the list.
              requestOpened = true;
            },
            onFirstChunk: (chunk) => {
              if (!ref || isStale()) return;
              // The first chunk carries the stored message. Tool references
              // may already have arrived through an earlier tool event, so
              // they are merged rather than replaced by the chunk's default.
              const { mcp_tool_references, ...stored } = chunk;
              Object.assign(ref, stored);
              mergeToolReferences(mcp_tool_references);
              this.#markDiagnosticsPending(ref.id);
              this.currentConversation.id = chunk.session_id;
              this.missingConversation = false;
              this.currentConversation.name = question;
            },
            onText: (text) => {
              if (!ref) return;
              if (isStale()) {
                abortController?.abort();
                return;
              }

              if (!ensureCurrentSession(text)) return;

              // Hold back text that may still become an <inref> citation tag.
              let textToAdd = text.answer;
              if (text.answer.includes("<") || inrefBuffer) {
                [textToAdd, inrefBuffer] = splitPendingInref(inrefBuffer + text.answer);
              }

              // Buffer text for frame-aligned rendering (reduces jitter)
              if (textToAdd) {
                if (!browser || typeof requestAnimationFrame !== "function") {
                  ref.answer += textToAdd;
                } else {
                  this.#streamBuffer += textToAdd;

                  if (this.#streamBuffer.length >= this.#producerFlushThreshold) {
                    ref.answer += this.#streamBuffer;
                    this.#streamBuffer = "";
                    this.#lastFlushTime = performance.now();
                  }

                  // Start or continue the rAF flush loop
                  this.#startStreamBuffering(ref);
                }
              }

              ref.references = text.references;
            },
            onReasoning: (event) => {
              if (!ref || isStale()) return;
              if (!ensureCurrentSession(event)) return;

              if (!browser || typeof requestAnimationFrame !== "function") {
                this.#appendReasoning(ref, event.reasoning);
                return;
              }

              // Buffer through the same frame-aligned loop as answer text.
              this.#reasoningBuffer += event.reasoning;
              if (this.#reasoningBuffer.length >= this.#producerFlushThreshold) {
                this.#appendReasoning(ref, this.#reasoningBuffer);
                this.#reasoningBuffer = "";
                this.#lastFlushTime = performance.now();
              }
              this.#startStreamBuffering(ref);
            },
            onImage: (image) => {
              if (!ref || isStale()) return;
              if (!ensureCurrentSession(image)) return;
              // Each event carries the one file that was just saved. It joins
              // the files this answer already has (an answer may create several,
              // such as a query's export and the workbook built from it) and
              // takes the place of one placeholder of an image in the making.
              const { generated_files: arrived = [], tool_call_id: toolCallId, ...rest } = image;
              if (toolCallId) {
                this.#liveFileIdsByCall.set(toolCallId, [
                  ...(this.#liveFileIdsByCall.get(toolCallId) ?? []),
                  ...arrived.map((file) => file.id)
                ]);
              }
              const kept = ref.generated_files.filter(
                (file) => file.id !== "" && !arrived.some((other) => other.id === file.id)
              );
              const placeholders = ref.generated_files
                .filter((file) => file.id === "")
                .slice(arrived.length);
              Object.assign(ref, rest);
              ref.generated_files = [...kept, ...arrived, ...placeholders];
            },
            onEneoEvent: (event) => {
              if (isStale()) return;
              if (!ensureCurrentSession(event)) return;

              if (event.eneo_event_type === "widget_specialist_answer" && ref) {
                ref.widget_specialist_answers = event.widget_specialist_answers;
                return;
              }

              if (event.eneo_event_type === "consultation" && "consultations" in event && ref) {
                const stored = new SvelteMap(
                  (ref.consultations ?? []).map((item) => [item.id, item])
                );
                for (const consultation of event.consultations) {
                  const previous = stored.get(consultation.id);
                  stored.set(consultation.id, consultation);
                  const awaiting = awaitingToolCalls(consultation);
                  if (awaiting.length > 0 && consultation.approval_id) {
                    this.pendingToolApproval = {
                      approvalId: consultation.approval_id,
                      tools: awaiting
                    };
                  } else if (previous?.approval_id === this.pendingToolApproval?.approvalId) {
                    this.pendingToolApproval = null;
                  }
                }
                ref.consultations = [...stored.values()].sort((a, b) => a.ordinal - b.ordinal);
                return;
              }

              if (event.eneo_event_type === "token_usage" && "usage" in event) {
                // Reflect token usage on the live message so reload-from-history
                // matches the in-memory state, then expose the running context
                // fill for the UI bar.
                const usage = event.usage;
                if (ref) {
                  ref.num_tokens_question = usage.prompt_tokens;
                  ref.num_tokens_answer = usage.completion_tokens;
                  ref.context_prompt_tokens = usage.context_prompt_tokens ?? usage.prompt_tokens;
                  ref.context_completion_tokens =
                    usage.context_completion_tokens ?? usage.completion_tokens;
                  ref.skill_context_tokens = usage.skill_context_tokens;
                }
                this.lockedInputTokens = usage.context_prompt_tokens ?? usage.prompt_tokens;
                this.lockedOutputTokens =
                  usage.context_completion_tokens ?? usage.completion_tokens;
                this.lockedSkillTokens = usage.skill_context_tokens;
                this.assistantPromptTokens = 0;
                this.assistantAttachmentTokens = 0;
                this.assistantSkillTokens = 0;
              }
            },
            onToolCallDelta: (event) => {
              if (!ref || isStale()) return;
              if (!ensureCurrentSession(event)) return;
              const text =
                (this.#argumentText.get(event.tool_call_id) ?? "") + event.arguments_delta;
              this.#argumentText.set(event.tool_call_id, text);
              this.#partialArguments.set(event.tool_call_id, readPartialStringArguments(text));
              if (this.#viewCallIds.has(event.tool_call_id)) {
                this.#partialInputs.set(event.tool_call_id, readPartialArguments(text));
              }
            },
            onToolCall: (event) => {
              // Guard order matches the other SSE handlers: ref is only set
              // after onFirstChunk lands, so an early tool_call event would
              // otherwise crash trying to read mcp_tool_calls on undefined.
              if (!ref || isStale()) return;
              if (!ensureCurrentSession(event)) return;
              this.#noteViewCalls(event.tools);
              // Store tool calls for rendering with translations
              // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
              if (!ref.mcp_tool_calls) {
                // @ts-expect-error - mcp_tool_calls is not in the static type
                ref.mcp_tool_calls = [];
              }
              // Update existing tool calls or add new ones (avoid duplicates from approval flow)
              for (const tool of event.tools as Array<{
                tool_call_id?: string;
                [key: string]: unknown;
              }>) {
                // @ts-expect-error - mcp_tool_calls is a runtime property
                const existingIndex = ref.mcp_tool_calls.findIndex(
                  (t: { tool_call_id?: string }) =>
                    t.tool_call_id && t.tool_call_id === tool.tool_call_id
                );
                if (existingIndex >= 0) {
                  // Update existing entry with approval status
                  // eslint-disable-next-line @typescript-eslint/no-explicit-any
                  const mcpCalls = (ref as any).mcp_tool_calls;
                  mcpCalls[existingIndex] = {
                    ...mcpCalls[existingIndex],
                    ...tool
                  };
                } else {
                  // @ts-expect-error - mcp_tool_calls is a runtime property
                  ref.mcp_tool_calls.push(tool);
                }
              }
              mergeToolReferences(
                (event as unknown as { mcp_tool_references?: Array<{ id: string }> })
                  .mcp_tool_references
              );
            },
            onToolApprovalRequired: (event) => {
              if (!ref || isStale()) return;
              if (!ensureCurrentSession(event)) return;
              // tool_approval_required can race ahead of onFirstChunk when the
              // model returns a tool call before any text; the message is
              // already in the list, so the approval UI has something to
              // attach to either way.
              this.currentConversation.id = event.session_id;
              this.#noteViewCalls(event.tools);
              // Add tools to the message so they display in the UI
              // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
              if (!ref.mcp_tool_calls) {
                // @ts-expect-error - mcp_tool_calls is not in the static type
                ref.mcp_tool_calls = [];
              }
              // Merge by tool_call_id — a "pending" tool_call event may already
              // have registered these calls, and a blind push would duplicate them.
              for (const tool of event.tools as Array<{
                tool_call_id?: string;
                [key: string]: unknown;
              }>) {
                // @ts-expect-error - mcp_tool_calls is a runtime property
                const existingIndex = ref.mcp_tool_calls.findIndex(
                  (t: { tool_call_id?: string }) =>
                    t.tool_call_id && t.tool_call_id === tool.tool_call_id
                );
                if (existingIndex >= 0) {
                  // eslint-disable-next-line @typescript-eslint/no-explicit-any
                  const mcpCalls = (ref as any).mcp_tool_calls;
                  mcpCalls[existingIndex] = {
                    ...mcpCalls[existingIndex],
                    ...tool
                  };
                } else {
                  // @ts-expect-error - mcp_tool_calls is a runtime property
                  ref.mcp_tool_calls.push(tool);
                }
              }
              // Set pending approval state - UI will show inline approval buttons
              this.pendingToolApproval = {
                approvalId: event.approval_id,
                tools: event.tools
              };
            },
            onToolApprovalTimeout: (event) => {
              if (isStale()) return;
              if (!ensureCurrentSession(event)) return;
              // Backend timed out waiting for approval — clear pending state so the
              // approval UI no longer targets a dead approval_id, and merge the
              // timeout_denied status into the rendered tool calls so the user sees
              // what happened instead of stuck "Approve/Deny" buttons.
              if (
                this.pendingToolApproval &&
                this.pendingToolApproval.approvalId === event.approval_id
              ) {
                this.pendingToolApproval = null;
              }
              if (ref) {
                // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
                if (!ref.mcp_tool_calls) {
                  // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
                  ref.mcp_tool_calls = [];
                }
                for (const tool of event.tools) {
                  // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
                  const existingIndex = ref.mcp_tool_calls.findIndex(
                    (t: { tool_call_id?: string }) =>
                      t.tool_call_id && t.tool_call_id === tool.tool_call_id
                  );
                  if (existingIndex >= 0) {
                    // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
                    ref.mcp_tool_calls[existingIndex] = {
                      // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
                      ...ref.mcp_tool_calls[existingIndex],
                      ...tool
                    };
                  } else {
                    // @ts-expect-error - mcp_tool_calls is a runtime property for streaming
                    ref.mcp_tool_calls.push(tool);
                  }
                }
              }
            }
          }
        });
      } catch (error) {
        if (!requestOpened && ref) {
          // The backend never took the question, so the pending echo comes
          // back out. Found by identity: a newer request may have pushed its
          // own message after this one, and a replaced conversation no longer
          // holds it at all.
          const index = this.currentConversation.messages.indexOf(ref);
          if (index !== -1) this.currentConversation.messages.splice(index, 1);
        }
        if (isStale()) {
          // Left while its answer was written, which ends the request. The
          // conversation is saved, and belongs in the list from then on. A
          // partner opened instead has already loaded a list of its own.
          if (requestOpened && this.#chatPartner.id === partnerId) this.reloadHistory();
          return;
        }
        flushReceivedContent();

        if (!requestOpened) {
          // Nothing was sent: propagate so ConversationInput can restore the
          // user's input (silently for a cancel).
          if (!isAbortError(error) && !isUploadsNotReady(error)) console.error(error);
          throw error;
        }

        const streamAborted = abortController?.signal.aborted === true || isAbortError(error);
        if (streamAborted) {
          // Backend persists the user's message before stream start and best-effort
          // saves a partial assistant reply on abort, so the conversation survives a
          // refresh. Falling through to reloadHistory() (below) syncs the sidebar with
          // the now-persisted state instead of leaving the new session invisible until
          // a manual reload.
        } else if (
          ref &&
          error instanceof EneoError &&
          !ref.answer &&
          (ref.consultations?.length ?? 0) === 0
        ) {
          // If streaming started but no content arrived yet, remove the empty
          // message. Specialist steps count as content: an orchestrated turn
          // that fails before its synthesis keeps them, with the notice below.
          this.currentConversation.messages.pop();
          this.#clearDiagnosticsPending(ref.id);
          console.error(error);
          throw error;
        } else if (!this.#inlineStreamErrors) {
          // The partial answer stays as it arrived; the caller says it broke off.
          console.error(error);
          throw error;
        } else {
          // Error during streaming — show inline in the conversation. A known
          // reason says whose side failed; anything else keeps its details
          // for a support report.
          let message = getAnswerFailureMessage(error);
          if (message === undefined) {
            message = m.chat_answer_failed();
            if (error instanceof EneoError) {
              const details = error.getReadableMessage() || error.message;
              message += `\n\`\`\`\n${error.code}: "${details}"\n\`\`\``;
            } else if (error instanceof Object && "message" in error && "name" in error) {
              message += `\n\`\`\`\n${error.name}: "${error.message}"\n\`\`\``;
            }
          }

          // What has been read stays, as it does in the saved conversation.
          // Half a citation never becomes one now.
          const failed =
            this.currentConversation.messages[this.currentConversation.messages?.length - 1];
          const [read] = splitPendingInref(failed.answer);
          failed.answer = read ? withNoticeBelow(read, message) : message;
          console.error(error);
        }
      } finally {
        stopMirroringUploads?.();
        if (this.#streamGen === streamGen) {
          this.#streamAbort = null;
          flushReceivedContent();
          this.#activeDiagnosticsStreamGeneration = null;
          if (this.debugPanelOpen) {
            void this.#confirmPendingDiagnosticsMessages();
          }
        }
      }

      this.reloadHistory();

      // The $effect in constructor now handles automatic token calculation
    }
  );

  #markDiagnosticsPending(messageId: string | null | undefined) {
    if (!messageId || this.#pendingDiagnosticsMessageIds.includes(messageId)) return;
    this.#pendingDiagnosticsMessageIds = [...this.#pendingDiagnosticsMessageIds, messageId];
  }

  #clearDiagnosticsPending(messageId: string | null | undefined) {
    if (!messageId) return;
    this.#pendingDiagnosticsMessageIds = this.#pendingDiagnosticsMessageIds.filter(
      (pendingMessageId) => pendingMessageId !== messageId
    );
  }

  #resetConversationDiagnostics() {
    this.#finalizeStream();
    this.#streamGen += 1;
    this.#streamAbort?.abort();
    this.#streamAbort = null;
    this.#activeDiagnosticsStreamGeneration = null;
    this.setDebugPanelOpen(false);
    this.#pendingDiagnosticsMessageIds = [];
    this.#failedDiagnosticsRefreshSessionId = null;
  }

  async #confirmPendingDiagnosticsMessages() {
    // A manual retry must never replace or otherwise reconcile the live message
    // while SSE callbacks still own it. The existing pending queue is drained by
    // the terminal stream path above.
    if (this.#activeDiagnosticsStreamGeneration !== null) return;

    const sessionId = this.currentConversation.id;
    const pendingMessageIds = [...this.#pendingDiagnosticsMessageIds];
    if (!sessionId || pendingMessageIds.length === 0) return;

    this.#failedDiagnosticsRefreshSessionId = null;
    for (const messageId of pendingMessageIds) {
      try {
        await this.getTurnDiagnostics(sessionId, messageId);
        if (this.currentConversation.id !== sessionId) return;
        this.#clearDiagnosticsPending(messageId);
      } catch (error) {
        if (
          this.currentConversation.id === sessionId &&
          this.#pendingDiagnosticsMessageIds.includes(messageId)
        ) {
          this.#failedDiagnosticsRefreshSessionId = sessionId;
        }
        console.error("Could not confirm persisted turn metadata for diagnostics", error);
      }
    }
  }

  // Fetch prompt tokens and effective limit from backend.
  // When loading an existing conversation, approximate history tokens from message text.
  // Actual token counts are updated via SSE token_usage events after each LLM response.
  // Submit approval decisions for pending tool calls
  async submitToolApproval(decisions: Array<{ tool_call_id: string; approved: boolean }>) {
    if (!this.pendingToolApproval) {
      console.warn("[ChatService] No pending tool approval to submit");
      return;
    }

    try {
      await this.#eneo.conversations.approveTools({
        approvalId: this.pendingToolApproval.approvalId,
        decisions
      });
    } catch (error) {
      console.error("[ChatService] Failed to submit tool approval:", error);
      throw error;
    } finally {
      // Clear pending approval regardless of success/failure
      this.pendingToolApproval = null;
    }
  }

  // Helper to approve all pending tools
  async approveAllTools() {
    if (!this.pendingToolApproval) return;

    const decisions = this.pendingToolApproval.tools.map((tool) => ({
      tool_call_id: tool.tool_call_id!,
      approved: true
    }));

    await this.submitToolApproval(decisions);
  }

  // Helper to reject all pending tools
  async rejectAllTools() {
    if (!this.pendingToolApproval) return;

    const decisions = this.pendingToolApproval.tools.map((tool) => ({
      tool_call_id: tool.tool_call_id!,
      approved: false
    }));

    await this.submitToolApproval(decisions);
  }

  // Approve a single tool and keep others pending
  async approveTool(toolCallId: string) {
    if (!this.pendingToolApproval) return;

    // Submit approval for this tool
    await this.#eneo.conversations.approveTools({
      approvalId: this.pendingToolApproval.approvalId,
      decisions: [{ tool_call_id: toolCallId, approved: true }]
    });

    // Remove the approved tool from pending list
    const remainingTools = this.pendingToolApproval.tools.filter(
      (t) => t.tool_call_id !== toolCallId
    );

    if (remainingTools.length === 0) {
      // All tools processed, clear pending state
      this.pendingToolApproval = null;
    } else {
      // Update pending tools
      this.pendingToolApproval = {
        ...this.pendingToolApproval,
        tools: remainingTools
      };
    }
  }

  // Deny a single tool and keep others pending
  async denyTool(toolCallId: string) {
    if (!this.pendingToolApproval) return;

    // Submit denial for this tool
    await this.#eneo.conversations.approveTools({
      approvalId: this.pendingToolApproval.approvalId,
      decisions: [{ tool_call_id: toolCallId, approved: false }]
    });

    // Remove the denied tool from pending list
    const remainingTools = this.pendingToolApproval.tools.filter(
      (t) => t.tool_call_id !== toolCallId
    );

    if (remainingTools.length === 0) {
      // All tools processed, clear pending state
      this.pendingToolApproval = null;
    } else {
      // Update pending tools
      this.pendingToolApproval = {
        ...this.pendingToolApproval,
        tools: remainingTools
      };
    }
  }
}

const [getChatService, createChatService] = createClassContext("Chat service", ChatService);
export { getChatService };

/** The chat of the page that calls this, for as long as the page is there. */
export function initChatService(...args: ConstructorParameters<typeof ChatService>) {
  const chat = createChatService(...args);
  onDestroy(() => chat.letGo());
  return chat;
}

function withNoticeBelow(answer: string, notice: string) {
  // In a code block that was never ended, the notice would be read as code.
  const below = marked.lexer(`${answer}\n\n.`).at(-1);
  const open = below?.type === "code" ? /[`~]+/.exec(below.raw)?.[0] : undefined;
  return `${answer}${open ? `\n${open}` : ""}\n\n${notice}`;
}

function partnerRuntimeSignature(partner: ChatPartner | undefined) {
  if (!partner) return "";

  if ("completion_model" in partner) {
    const effectiveConfig = partner.effective_config;
    return JSON.stringify({
      id: partner.id,
      type: partner.type,
      name: partner.name,
      completion_model_id: partner.completion_model?.id ?? null,
      specialists: partner.specialists?.map(({ id, available_in_chat, is_help_assistant }) => [
        id,
        available_in_chat,
        is_help_assistant
      ]),
      models_enforced: effectiveConfig?.models_enforced ?? false,
      default_model_id: effectiveConfig?.default_model?.id ?? null,
      locked_model_id: effectiveConfig?.locked_model?.id ?? null,
      available_model_ids: effectiveConfig?.available_models.map((model) => model.id) ?? [],
      // Include the MCP and prompt dimensions: a policy edit that touches only
      // these (same id + model) must still replace the partner, or the composer
      // keeps listing stale MCP servers / a stale enforced-prompt state.
      mcp_enforced: effectiveConfig?.mcp_enforced ?? false,
      available_mcp_server_ids:
        effectiveConfig?.available_mcp_servers?.map((server) => server.id) ?? [],
      default_disabled_mcp_server_ids: effectiveConfig?.default_disabled_mcp_server_ids ?? [],
      enabled_capabilities: partner.enabled_capabilities ?? [],
      available_capabilities: partner.available_capabilities ?? [],
      effective_capabilities: effectiveConfig?.enabled_capabilities ?? [],
      effective_capability_availability: effectiveConfig?.available_capabilities ?? [],
      default_disabled_capabilities: effectiveConfig?.default_disabled_capabilities ?? [],
      prompt_locked: effectiveConfig?.prompt_locked ?? false,
      prompt_tokens: partner.model_info?.prompt_tokens ?? null,
      attachment_ids: partner.attachments?.map((attachment) => attachment.id) ?? []
    });
  }

  return JSON.stringify({
    id: partner.id,
    type: partner.type,
    name: partner.name,
    assistant_ids: partner.tools?.assistants.map((assistant) => assistant.id) ?? []
  });
}

function emptyMessage(partial?: Partial<ConversationMessage>): ConversationMessage {
  return {
    generated_files: [],
    question: "",
    answer: "",
    references: [],
    files: [],
    tools: {
      assistants: []
    },
    tool_calls: [],
    num_tokens_question: 0,
    num_tokens_answer: 0,
    ...partial
  };
}

function emptyConversation(): Conversation {
  return {
    id: "",
    name: "New conversation",
    messages: []
  };
}
