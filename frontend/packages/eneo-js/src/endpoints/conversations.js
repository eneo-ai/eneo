import { negotiatedSession } from "../chat/answer-content.js";
/** @typedef {import('../types/resources').Assistant} Assistant */
/** @typedef {import('../types/resources').GroupChat} GroupChat */
/** @typedef {import('../types/resources').ChatPartner} ChatPartner */
/** @typedef {import('../types/resources').Conversation} Conversation */
/** @typedef {import('../types/resources').AssistantResponse} AssistantResponse */
/** @typedef {import('../types/resources').Group} Group */
/** @typedef {import('../types/resources').PromptSparse} PromptSparse */

import { EneoError } from "../client/client.js";
import { readConversationStream } from "./conversation-stream.js";

/**
 * @param {import('../client/client').Client} client Provide a client with which to call the endpoints
 */
export function initConversations(client) {
  return {
    /**
     * List all conversations of an assistant / group chat.
     * @param {Object} params
     * @param {ChatPartner} params.chatPartner
     * @param {{limit?: number, cursor?: string | undefined }} [params.pagination] - The number of sessions to retrieve.
     * @returns {Promise<import('../types/resources').Paginated<import("../types/resources").ConversationSparse>>} - Paginated list of sessions. Combines the pagination info with the items.
     * @throws {EneoError}
     * */
    list: async ({ chatPartner, pagination }) => {
      /**  @type {{assistant_id?: string, group_chat_id?: string}} */
      const target = {
        assistant_id: undefined,
        /** @deprecated Group chats are replaced by assistants with specialists; pass an assistant. */
        group_chat_id: undefined
      };

      if (chatPartner.type === "assistant" || chatPartner.type === "default-assistant") {
        target.assistant_id = chatPartner.id;
      } else if (chatPartner.type === "group-chat") {
        target.group_chat_id = chatPartner.id;
      } else {
        throw new EneoError(
          "Asking a question requires one of 'assistant' or 'groupChat' to be specified",
          "CONNECTION",
          0,
          0
        );
      }

      const res = await client.fetch("/api/v1/conversations/", {
        method: "get",
        params: { query: { ...pagination, ...target } }
      });
      return res;
    },

    /**
     * Get a conversation with the requested answer representation.
     * @template {import('../chat/answer-content.js').AnswerFormat | undefined} [Format=undefined]
     * @param {{id: string}} conversation
     * @param {{answerFormat?: Format}} [options]
     */
    get: async (conversation, options) => {
      const session = await client.fetch("/api/v1/conversations/{session_id}/", {
        method: "get",
        params: {
          path: { session_id: conversation.id },
          query: { answer_format: options?.answerFormat }
        }
      });
      return negotiatedSession(session, options?.answerFormat);
    },

    /**
     * Rename a conversation.
     * NOTE: This endpoint exists in backend, but the generated schema types may lag behind.
     * We intentionally bypass type checking here to keep runtime behavior working until types are regenerated.
     * @param  {{id: string} | Conversation} conversation conversation
     * @param  {{name: string}} body rename payload
     * @returns {Promise<Conversation>} Updated conversation
     * @throws {EneoError}
     * */
    rename: async (conversation, body) => {
      const { id: session_id } = conversation;

      const res = await client.fetch("/api/v1/conversations/{session_id}/name/", {
        method: "patch",
        params: { path: { session_id } },
        requestBody: {
          "application/json": body
        }
      });

      return res;
    },

    /**
     * Lazy-fetch the persisted upstream response of a single tool call.
     * @param  {{ sessionId: string, toolCallId: string }} params
     * @returns {Promise<{tool_call_id: string, result?: string | null, mcp_tool_name?: string | null, structured_content?: Record<string, unknown> | null, is_error?: boolean}>}
     * @throws {EneoError}
     */
    getToolCallResult: async ({ sessionId, toolCallId }) => {
      const res = await client.fetch(
        "/api/v1/conversations/{session_id}/tool-calls/{tool_call_id}/result/",
        {
          method: "get",
          params: { path: { session_id: sessionId, tool_call_id: toolCallId } }
        }
      );
      return res;
    },

    /**
     * Call a tool for the interactive view (MCP App) of an earlier tool call.
     * The tool runs on the view's own server and its result goes to the view.
     * @param {{ sessionId: string, toolCallId: string, viewId: string, name: string, arguments?: Record<string, unknown> }} params
     * @returns {Promise<import('../types/schema').components["schemas"]["ViewToolCallResultPublic"]>}
     * @throws {EneoError}
     */
    callToolFromView: async ({ sessionId, toolCallId, viewId, name, arguments: args }) => {
      return await client.fetch(
        "/api/v1/conversations/{session_id}/tool-calls/{tool_call_id}/app-calls/",
        {
          method: "post",
          params: { path: { session_id: sessionId, tool_call_id: toolCallId } },
          requestBody: {
            "application/json": { view_id: viewId, name, arguments: args ?? {} }
          }
        }
      );
    },

    /**
     * Check the formats this document's current provider can export.
     * @param {{ sessionId: string, fileId: string }} params
     * @returns {Promise<import('../types/schema').components["schemas"]["DocumentExportAvailability"]>}
     */
    getDocumentExportAvailability: async ({ sessionId, fileId }) => {
      return await client.fetch("/api/v1/conversations/{session_id}/documents/{file_id}/export/", {
        method: "get",
        params: { path: { session_id: sessionId, file_id: fileId } }
      });
    },

    /**
     * Export a Markdown document the assistant created in a conversation as
     * Word or PDF. The file is rendered for this download and not stored.
     * @param {{ sessionId: string, fileId: string, format: "docx" | "pdf" }} params
     * @returns {Promise<Blob>}
     * @throws {EneoError} 409 with code `document_export_unavailable` when the assistant has no tool that creates documents
     */
    exportDocument: async ({ sessionId, fileId, format }) => {
      return await client.download(
        "/api/v1/conversations/{session_id}/documents/{file_id}/export/",
        {
          method: "post",
          params: { path: { session_id: sessionId, file_id: fileId } },
          requestBody: { "application/json": { format } }
        }
      );
    },

    /**
     * Save the reader's edited Markdown of a conversation document as its
     * next version. The version joins the turn that made the document.
     * @param {{ sessionId: string, fileId: string, content: string }} params the version edited from, and the whole document
     * @returns {Promise<import("../types/schema").components["schemas"]["FilePublic"]>} the saved version (the one edited from when nothing changed)
     * @throws {EneoError}
     */
    saveDocumentVersion: async ({ sessionId, fileId, content }) => {
      return await client.fetch(
        "/api/v1/conversations/{session_id}/documents/{file_id}/versions/",
        {
          method: "post",
          params: { path: { session_id: sessionId, file_id: fileId } },
          requestBody: { "application/json": { content } }
        }
      );
    },

    /**
     * Load body-free diagnostics for one persisted chat turn.
     * @param {{ sessionId: string, messageId: string }} params
     * @returns {Promise<import('../types/resources').ChatTurnDiagnostics>}
     * @throws {EneoError}
     */
    getTurnDiagnostics: async ({ sessionId, messageId }) => {
      return await client.fetch(
        "/api/v1/conversations/{session_id}/messages/{message_id}/diagnostics/",
        {
          method: "get",
          params: { path: { session_id: sessionId, message_id: messageId } }
        }
      );
    },

    /**
     * Delete a specific conversation.
     * @param  {{id: string} | Conversation} conversation conversation
     * @returns {Promise<true>} true on success, otherwise throws
     * @throws {EneoError}
     * */
    delete: async (conversation) => {
      const { id: session_id } = conversation;
      await client.fetch("/api/v1/conversations/{session_id}/", {
        method: "delete",
        params: { path: { session_id } }
      });
      return true;
    },

    /**
     * Ask an assistant a question. By default the answer is streamed from the backend, you can act on partial answer updates
     * with the onChunk callback. Once the answer has been fully received a complete `Session` object will be returned.
     * @template {import('../chat/answer-content.js').AnswerFormat | undefined} [Format=undefined]
     * @param {Object} params Ask parameters
     * @param {ChatPartner} [params.chatPartner] Which assistant to ask
     * @param {{id: string} | Conversation} [params.conversation]  Id of a conversation to continue
     * @param {string} params.question Question to ask
     * @param {{id: string}[] | undefined} params.files Files to pass on
     * @param {boolean} [params.requireToolApproval] Should tool calls require user approval before execution? Defaults to false
     * @param {("web_search" | "image_generation" | "file_analysis" | "file_creation" | "charts" | "compute")[]} [params.disabledCapabilities] Capability purposes disabled for this request
     * @param {string[]} [params.disabledMcpServerIds] MCP server ids the user switched off for this message
     * @param {{assistants: {id: string; handle: string}[]} | undefined} [params.tools] Tool use
     * @param {Format} [params.answerFormat]
     * @param {import("./conversation-stream.js").ConversationStreamCallbacks<NoInfer<Format>>} [params.callbacks]
     * @param {AbortController} [params.abortController] Optionally pass in an AbortController that can abort the stream
     * @throws {EneoError}
     * */
    ask: async ({
      chatPartner,
      conversation,
      question,
      files,
      tools,
      requireToolApproval,
      disabledMcpServerIds,
      disabledCapabilities,
      answerFormat,
      abortController,
      callbacks
    }) => {
      /**  @type { {session_id?: string, assistant_id?: string, group_chat_id?: string}} */
      const target = {
        session_id: undefined,
        assistant_id: undefined,
        /** @deprecated Group chats are replaced by assistants with specialists; pass an assistant. */
        group_chat_id: undefined
      };

      if (conversation?.id && conversation.id.trim() !== "") {
        target.session_id = conversation.id;
      } else if (chatPartner?.id) {
        if (chatPartner.type === "assistant" || chatPartner.type === "default-assistant") {
          target.assistant_id = chatPartner.id;
        } else target.group_chat_id = chatPartner.id;
      } else {
        throw new EneoError(
          "Asking a question requires on of 'session', 'assistant', 'groupChat' to be specified",
          "CONNECTION",
          0,
          0
        );
      }

      const response = await readConversationStream(
        client,
        "/api/v1/conversations/",
        {
          params: { query: { version: 2, ...(answerFormat && { answer_format: answerFormat }) } },
          requestBody: {
            "application/json": {
              ...target,
              question,
              files,
              tools,
              stream: true,
              require_tool_approval: requireToolApproval,
              disabled_capabilities: disabledCapabilities,
              // Spread (not a direct property) so it doesn't trip excess-property
              // checks until schema.d.ts is regenerated via `bun run update`.
              ...(disabledMcpServerIds && disabledMcpServerIds.length > 0
                ? { disabled_mcp_server_ids: disabledMcpServerIds }
                : {})
            }
          }
        },
        callbacks,
        abortController,
        answerFormat
      );

      return response;
    },

    /**
     * Estimate exact token cost a request would add to context, without sending.
     * Excludes RAG/web-search content (selected at request time).
     * Caller should debounce; concurrent requests aren't aborted server-side.
     * @param {Object} params
     * @param {ChatPartner} [params.chatPartner] Target assistant or group chat (used when no conversation yet)
     * @param {{id: string} | Conversation} [params.conversation] Existing conversation to continue
     * @param {string} params.question The pending input
     * @param {{id: string}[]} [params.files] Pending file attachments
     * @param {import("../types/resources").ConversationTools} [params.tools] Pending assistant target
     * @param {string} [params.assistantPrompt] Unsaved assistant prompt override
     * for config-time baseline estimates
     * @param {{id: string, inline_text?: boolean}[]} [params.attachments] Unsaved persistent
     * attachments with their mode, for config-time estimates; ones marked "open with tool"
     * are excluded from the count
     * @returns {Promise<import('../types/resources').PreflightResponse>}
     * @throws {EneoError}
     */
    preflight: async ({
      chatPartner,
      conversation,
      question,
      files,
      tools,
      assistantPrompt,
      attachments
    }) => {
      /** @type {{session_id?: string, assistant_id?: string, group_chat_id?: string}} */
      const target = {
        session_id: undefined,
        assistant_id: undefined,
        /** @deprecated Group chats are replaced by assistants with specialists; pass an assistant. */
        group_chat_id: undefined
      };

      if (conversation?.id && conversation.id.trim() !== "") {
        target.session_id = conversation.id;
      } else if (chatPartner?.id) {
        if (chatPartner.type === "assistant" || chatPartner.type === "default-assistant") {
          target.assistant_id = chatPartner.id;
        } else target.group_chat_id = chatPartner.id;
      } else {
        throw new EneoError(
          "Preflight requires one of session, assistant, or groupChat",
          "CONNECTION",
          0,
          0
        );
      }

      const res = await client.fetch("/api/v1/conversations/preflight", {
        method: "post",
        requestBody: {
          "application/json": {
            ...target,
            question,
            file_ids: (files ?? []).map((f) => f.id),
            tools,
            assistant_prompt: assistantPrompt,
            attachments: attachments?.map((a) => ({ id: a.id, inline_text: a.inline_text ?? true }))
          }
        }
      });
      return res;
    },

    /**
     * Submit approval decisions for pending tool calls.
     * @param {Object} params Approval parameters
     * @param {string} params.approvalId The approval ID from the tool_approval_required event
     * @param {Array<{tool_call_id: string, approved: boolean}>} params.decisions Approval decisions for each tool
     * @returns {Promise<{status: string}>} Status response
     * @throws {EneoError}
     * */
    approveTools: async ({ approvalId, decisions }) => {
      /** @type {{status: string}} */
      // @ts-ignore - response type is unknown in schema
      const res = await client.fetch("/api/v1/conversations/approve-tools/", {
        method: "post",
        params: { query: { approval_id: approvalId } },
        // @ts-ignore - requestBody is optional in schema but we always send decisions
        requestBody: {
          "application/json": decisions
        }
      });
      return res;
    }
  };
}
