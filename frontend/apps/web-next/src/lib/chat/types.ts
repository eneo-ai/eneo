import type { UIMessage } from "ai";
import type { Schema } from "@/lib/api/models";

/** Chat partner discriminator; mirrors the Svelte app's URL contract. */
export type ChatPartnerType = "default-assistant" | "assistant" | "group-chat";

/** A knowledge source attached to a partner (collection or crawled website). */
export type KnowledgeOrigin = { id: string; name: string; kind: "collection" | "website" };

export type ChatPartner = {
  type: ChatPartnerType;
  id: string;
  name: string;
  allowedAttachments?: Schema<"FileRestrictions"> | null;
  completionModel?: {
    id: string;
    name: string;
    token_limit?: number | null;
    vision?: boolean;
    reasoning?: boolean;
    /**
     * Whether the model can call tools. The backend drops every tool (MCP
     * servers, capabilities, loopback knowledge and files) for a model
     * without it; only an explicit `true` counts (partner-model.ts).
     */
    supports_tool_calling?: boolean | null;
  } | null;
  /** Group chats: assistants available for @mentions. */
  mentionableAssistants?: { id: string; handle: string }[];
  /** Group chats: how many assistants take part (none: nobody can answer). */
  assistantCount?: number;
  /** Group chats: label which assistant answered. */
  showResponseLabel?: boolean;
  /** MCP servers that can be toggled for this partner when no policy overrides them. */
  mcpServers?: Schema<"MCPServerPublicDict">[];
  /** Includes unpublished links available during an editor's draft test. */
  hasConfiguredSpecialists?: boolean;
  /** The specialists the reader may use, by name, each with a link to its own chat. */
  specialists?: { id: string; name: string; iconId?: string | null; href: string }[];
  enabledCapabilities?: Schema<"AssistantPublic">["enabled_capabilities"];
  availableCapabilities?: Schema<"AssistantPublic">["available_capabilities"];
  /** Personal-assistant governance hints, including enforced MCP defaults. */
  effectiveConfig?: Schema<"EffectiveConfigPublic"> | null;
  /** Whether the partner exposes the conversation insights tab. */
  insightEnabled?: boolean;
  /** Invalidate estimates when this partner's saved context configuration changes. */
  preflightRevision?: string;
  permissions?: Schema<"AssistantPublic">["permissions"];
  /** Short description shown on the start screen (assistants, group chats). */
  description?: string | null;
  /** Uploaded icon id (tile image), when the partner has one. */
  iconId?: string | null;
  /** Name of the space the partner lives in (header subtitle). */
  spaceName?: string | null;
  /** The partner lives in the user's personal space (its default assistant is the personal assistant). */
  personalSpace?: boolean;
  /** The space's security classification label, when it has one. */
  securityClassification?: string | null;
  /** Collections and websites the partner searches (named activity steps and sources). */
  knowledge?: KnowledgeOrigin[];
  knowledgeMode?: Schema<"KnowledgeMode">;
};

export type CompletionModelInfo = {
  id: string;
  name: string;
  token_limit?: number | null;
  vision?: boolean | null;
  reasoning?: boolean | null;
} & Record<string, unknown>;

/**
 * What a turn told the model about the present, value for value: the instant
 * (`at`), the local `date` and `time` in `time_zone` (time is null for a turn
 * told the date alone), the ISO week and the offset as stated ("UTC+01:00").
 * The reader can open it next to the answer, so a wrong clock or zone is
 * theirs to see.
 */
export type StatedContext = Schema<"StatedContext">;

/** `data-session` part: v3's replacement for the v2 first_chunk metadata. */
export type SessionData = {
  session_id: string;
  completion_model: CompletionModelInfo | null;
  files: Schema<"FilePublic">[];
  web_search_references: { id: string; title: string; url: string }[];
  mcp_tool_references?: Schema<"McpToolReferencePublic">[];
  /**
   * The assistant that authored the answer: a group chat's member, or an
   * assistant's directed and historical replies (null = none / clarification).
   */
  answering_assistant?: { id: string; handle: string } | null;
  /** Absent for a turn that stated nothing. */
  stated_context?: StatedContext | null;
};

export type TokenUsageData = {
  /** Summed over every provider request in the turn (billing). */
  prompt_tokens: number;
  completion_tokens: number;
  turn_tokens: number;
  /** The final provider request only: what the context window holds. */
  context_prompt_tokens?: number;
  context_completion_tokens?: number;
};

export type ToolCallInfo = {
  server_name: string;
  tool_name: string;
  title?: string | null;
  arguments?: Record<string, unknown> | null;
  tool_call_id?: string | null;
  approved?: boolean | null;
  result_status?: string | null;
  /**
   * Whether the call ran on one of Eneo's own servers (loopback knowledge and
   * files, a built-in provider, Skill activation), decided by the server the
   * call was routed to rather than its display name. Rows persisted before
   * the flag existed carry none and fall back to the name.
   */
  is_internal?: boolean | null;
  /** Whether the call ran on a server built into Eneo (the bundled tool runtime). */
  is_bundled?: boolean | null;
  /** The tool's approved MCP App view, when it has one. */
  app_view?: ToolAppView | null;
};

/**
 * An approved MCP App view of a tool: the stored view to show for a call, the
 * server it belongs to and its render policy (`ui`, the view's `_meta.ui`).
 */
export type ToolAppView = {
  view_id: string;
  mcp_server_id: string;
  ui?: Record<string, unknown> | null;
};

/**
 * `providerMetadata.eneo` on a `dynamic-tool` part (`callProviderMetadata`
 * from the input chunks, `resultProviderMetadata` from the output chunk), the
 * same keys live and in history (CONTRACT.md → Tool calls). All optional: an
 * older backend or row may lack any of them.
 */
export type EneoToolMetadata = {
  server_name?: string | null;
  title?: string | null;
  purpose?: string | null;
  is_internal?: boolean | null;
  is_bundled?: boolean | null;
  app_view?: ToolAppView | null;
  approved?: boolean | null;
  result_status?: string | null;
  /** History only: the files the call produced (live: the `file` parts' `tool_call_id`). */
  generated_file_ids?: string[] | null;
  /** What a call on one of Eneo's own servers returned as data (a flow run's id); null for others. */
  structured_content?: Record<string, unknown> | null;
};

/**
 * `providerMetadata.eneo` on a `file` part: the generated file, plus the
 * tool call that produced it (null when unknown).
 */
export type EneoFileMetadata = Schema<"FilePublic"> & { tool_call_id?: string | null };

/**
 * The `data-tool-approval` part (CONTRACT.md → Tool approval). One part per
 * approval request, updated in place by its id (the approval_id):
 * `pending` while the backend waits for POST /api/v1/conversations/approve-tools/,
 * then `approved` (at least one call may run), `denied` (none may) or
 * `timeout_denied` (nobody decided in time). Per-call `approved` flags are
 * authoritative when the decisions were mixed.
 */
export type ToolApprovalData = {
  approval_id: string;
  status: "pending" | "approved" | "denied" | "timeout_denied";
  tools: ToolCallInfo[];
};

export type EneoDataParts = {
  session: SessionData;
  "mcp-tool-references": { mcp_tool_references: Schema<"McpToolReferencePublic">[] };
  "token-usage": TokenUsageData;
  "tool-approval": ToolApprovalData;
  consultation: Schema<"ConsultationInfo">;
  error: { code?: number | null; reason?: string | null };
};

/** A rating of one answer: 1 good, -1 bad, null not rated. */
export type AnswerRating = 1 | -1 | null;

/** Message metadata used when mapping persisted sessions (not streamed). */
export type EneoMessageMetadata = {
  /** Uploaded attachments on a user message. */
  files?: Schema<"FilePublic">[];
  /** Generated files on a persisted assistant message (fetched on demand). */
  generatedFiles?: Schema<"FilePublic">[];
  webSearchReferences?: { id: string; title: string; url: string }[];
  mcpToolReferences?: Schema<"McpToolReferencePublic">[];
  /**
   * `prompt`/`completion` sum every provider request in the turn (billing);
   * `contextPrompt`/`contextCompletion` are the final request alone, which is
   * what the context-usage meter shows. Null on rows saved before they were
   * recorded.
   */
  tokens?: {
    prompt?: number | null;
    completion?: number | null;
    contextPrompt?: number | null;
    contextCompletion?: number | null;
  };
  completionModel?: CompletionModelInfo | null;
  /** The assistant the backend names as the answerer (a group chat's member), when it names one. */
  answeringAssistant?: { id: string; handle: string } | null;
  /** When the message was created (ISO 8601), for the timestamp under answers. */
  createdAt?: string | null;
  /** A saved answer's stated context; a live answer has it in its session data. */
  statedContext?: StatedContext | null;
  /** A saved answer's rating by the conversation's owner. */
  feedback?: AnswerRating;
  /** A saved question whose turn ended without any answer (failed or stopped at once). */
  unanswered?: boolean;
  /** A saved group question can name its own recipient. */
  retryTools?: ConversationBody["tools"];
};

export type EneoUIMessage = UIMessage<EneoMessageMetadata, EneoDataParts>;

/** The request body of an answer request to the backend (v3). */
export type ConversationBody = {
  question: string;
  session_id?: string | null;
  assistant_id?: string | null;
  group_chat_id?: string | null;
  files: { id: string }[];
  tools?: { assistants: { id: string; handle: string }[] } | null;
  stream: true;
  disabled_capabilities?: Schema<"ConversationRequest">["disabled_capabilities"];
  require_tool_approval?: boolean;
  /** The chat shows a question the assistant asks (its `ask_user` step) above the composer. */
  allow_questions?: boolean;
  /** A flow message may narrow the tools available in the server's saved mode. */
  flow_draft_editing_allowed?: boolean;
  /** Only the flow chat can display a structured workflow proposal. */
  flow_sketch_enabled?: boolean;
  disabled_mcp_server_ids?: string[];
};
