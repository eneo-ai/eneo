/** @typedef {import('../types/resources').Assistant} Assistant */
/** @typedef {import('../types/resources').AssistantSession} AssistantSession */
/** @typedef {import('../types/resources').AssistantResponse} AssistantResponse */
/** @typedef {import('../types/resources').Group} Group */
/** @typedef {import('../types/resources').PromptSparse} PromptSparse */
/** @typedef {import('../client/client').EneoError} EneoError */

import { failedAnswer } from "./conversation-stream.js";

/**
 * @param {import('../client/client').Client} client Provide a client with which to call the endpoints
 */
export function initAssistants(client) {
  return {
    /**
     * List all assistants.
     * @param {{includeTenant?: boolean} | undefined} [options] Include all assistant's of this tenant (requires superuser)? Default to `false`
     * @returns {Promise<Assistant[]>}
     * @throws {EneoError}
     * */
    list: async (options) => {
      const for_tenant = options?.includeTenant ?? false;

      const res = await client.fetch("/api/v1/assistants/", {
        method: "get",
        params: { query: { for_tenant } }
      });
      return res.items;
    },

    /**
     * Create a new assistant
     * @param {import('../types/fetch').JSONRequestBody<"post", "/api/v1/assistants/"> | ({spaceId: string} & import('../types/fetch').JSONRequestBody<"post", "/api/v1/spaces/{id}/applications/assistants/">)} assistant
     * @throws {EneoError}
     * */
    create: async (assistant) => {
      if ("spaceId" in assistant) {
        const { spaceId: id, ...configuration } = assistant;
        const res = await client.fetch("/api/v1/spaces/{id}/applications/assistants/", {
          method: "post",
          params: {
            path: {
              id
            }
          },
          requestBody: {
            "application/json": configuration
          }
        });
        return res;
      }

      const res = await client.fetch("/api/v1/assistants/", {
        method: "post",
        requestBody: {
          "application/json": assistant
        }
      });
      return res;
    },

    /**
     * Transfer an assistant into a different space. Needs matching models to be available
     * Will throw error if not possible
     * @param {{assistant: {id: string}, targetSpace: {id: string}}} params
     * @throws {EneoError}
     * */
    transfer: async ({ assistant, targetSpace }) => {
      const { id } = assistant;
      await client.fetch("/api/v1/assistants/{id}/transfer/", {
        method: "post",
        params: { path: { id } },
        requestBody: {
          "application/json": {
            target_space_id: targetSpace.id
          }
        }
      });
      return true;
    },

    /**
     * Read the fixed instructions Eneo adds when consulting specialists.
     * @returns {Promise<import("../types/schema").components["schemas"]["SpecialistInstructions"]>}
     * @throws {EneoError}
     */
    getSpecialistInstructions: () =>
      client.fetch("/api/v1/assistants/specialist-instructions/", { method: "get" }),

    /**
     * Get info of an assistant via its id.
     * @param  {{id: string} | Assistant} assistant assistant
     * @returns {Promise<Assistant>} Full info about the queried assistant
     * @throws {EneoError}
     * */
    get: async (assistant) => {
      const { id } = assistant;
      const res = await client.fetch("/api/v1/assistants/{id}/", {
        method: "get",
        params: { path: { id } }
      });
      return res;
    },

    /**
     * Whether an active web widget publishes the assistant. Anyone who can read
     * the assistant may ask; nothing else about the widget is revealed.
     * @param {{id: string}} params
     * @returns {Promise<import("../types/schema").components["schemas"]["AssistantWidgetStatus"]>}
     * @throws {EneoError}
     * */
    getWidgetStatus: async ({ id }) => {
      const res = await client.fetch("/api/v1/assistants/{id}/widget-status/", {
        method: "get",
        params: { path: { id } }
      });
      return res;
    },

    /**
     * Update an existing assistant.
     * @param {Object} params
     * @param {{id: string} | Assistant} params.assistant The assistant you want to update
     * @param {import('../types/fetch').JSONRequestBody<"post", "/api/v1/assistants/{id}/">} params.update - Either provide the updated assistant or the parameters to update.
     * @returns {Promise<Assistant>} The updated assistant
     * */
    update: async ({ assistant, update }) => {
      const { id } = assistant;
      // We want to set the update to null instead of to an empty string
      update.description = update.description?.trim() === "" ? null : update.description;
      const res = await client.fetch("/api/v1/assistants/{id}/", {
        method: "post",
        params: { path: { id } },
        requestBody: { "application/json": update }
      });
      return res;
    },

    /**
     * Delete a specific assistant.
     * @param  {{id: string} | Assistant} assistant assistant
     * @returns {Promise<true>} true on success, otherwise throws
     * @throws {EneoError}
     * */
    delete: async (assistant) => {
      const { id } = assistant;
      await client.fetch("/api/v1/assistants/{id}/", {
        method: "delete",
        params: { path: { id } }
      });
      return true;
    },

    /**
     * Ask an assistant a question. By default the answer is streamed from the backend, you can act on partial answer updates
     * with the onChunk callback. Once the answer has been fully received a complete `Session` object will be returned.
     * @param {Object} params Ask parameters
     * @param  {{id: string} | Assistant} params.assistant Which assistant to ask
     * @param {{id: string | null} | AssistantSession | undefined} params.session Session Id of a session to continue, `null` to start a new session
     * @param {string} params.question Question to ask
     * @param {string[] | undefined} params.files IDs of files to attach to the question
     * @param {(partialResponse: AssistantResponse, controller: AbortController) => void} [params.onAnswer] Callback to run when a new token/word of the answer is received
     * @param {(response: Response) => Promise<void>} [params.onOpen] Callback to run once the initial response of the backend is received
     * @param {AbortController} [params.abortController] Optionally pass in an AbortController that can abort the stream
     * @param {("web_search" | "image_generation" | "file_analysis" | "file_creation" | "charts" | "compute")[]} [params.disabledCapabilities] Purpose-based opt-outs
     * @param {string[]} [params.disabledMcpServerIds] Ordinary server opt-outs
     * @returns {Promise<AssistantResponse>} Once the full answer is received it will be returned
     * @throws {EneoError}
     * */
    ask: async ({
      assistant,
      session,
      question,
      files,
      onAnswer,
      onOpen,
      abortController,
      disabledCapabilities,
      disabledMcpServerIds
    }) => {
      const { id } = assistant;
      const session_id = session?.id ?? undefined;

      let answer = "";
      /** @type AssistantResponse */
      let response = {};

      // Split into two branches so the path type narrows correctly per endpoint
      const streamArgs = session_id
        ? /** @type {const} */ ({
            endpoint: "/api/v1/assistants/{id}/sessions/{session_id}/",
            path: { id, session_id }
          })
        : /** @type {const} */ ({
            endpoint: "/api/v1/assistants/{id}/sessions/",
            path: { id }
          });

      await client.stream(
        streamArgs.endpoint,
        {
          params: { path: streamArgs.path, query: { version: 2 } },
          requestBody: {
            "application/json": {
              question,
              files,
              stream: true,
              disabled_capabilities: disabledCapabilities,
              disabled_mcp_server_ids: disabledMcpServerIds
            }
          }
        },
        {
          onOpen: async (response) => {
            if (onOpen) onOpen(response);
          },
          onMessage: (ev, controller) => {
            if (ev.data == "") return;
            if (ev.event === "error") throw failedAnswer(JSON.parse(ev.data));
            try {
              const data = JSON.parse(ev.data);
              response = data;
              if (data.answer) {
                answer += data.answer;
                if (onAnswer) onAnswer(data, controller);
              }
            } catch (e) {
              return;
            }
          }
        },
        abortController
      );

      response.question = question;
      response.answer = answer;
      return response;
    },

    /**
     * List all sessions of an assistant.
     * @param {Object} params
     * @param {{id: string} | Assistant} params.assistant
     * @param {{limit?: number, cursor?: string | undefined }} [params.pagination] - The number of sessions to retrieve.
     * @throws {EneoError}
     * */
    listSessions: async ({ assistant, pagination }) => {
      const { id } = assistant;
      const res = await client.fetch("/api/v1/assistants/{id}/sessions/", {
        method: "get",
        params: { path: { id }, query: pagination }
      });
      return res;
    },

    /**
     * Get a specific session of an assistant. This will also load the message history for this specific session
     * @param {Object} params
     * @param {{id: string}} params.assistant
     * @param {{id: string}} params.session
     * @returns {Promise<AssistantSession>}
     * @throws {EneoError}
     * */
    getSession: async ({ assistant, session }) => {
      const { id } = assistant;
      const { id: session_id } = session;
      const res = await client.fetch("/api/v1/assistants/{id}/sessions/{session_id}/", {
        method: "get",
        params: { path: { id, session_id } }
      });
      return res;
    },

    /**
     * Delete a specific session of an assistant. Returns the deleted session.
     * @param {Object} params
     * @param {{id: string} | Assistant} params.assistant
     * @param {{id: string} | AssistantSession} params.session
     * @returns {Promise<AssistantSession>}
     * @throws {EneoError}
     * */
    deleteSession: async ({ assistant, session }) => {
      const { id } = assistant;
      const { id: session_id } = session;
      const res = await client.fetch("/api/v1/assistants/{id}/sessions/{session_id}/", {
        method: "delete",
        params: { path: { id, session_id } }
      });
      return res;
    },

    /**
     * Get the list of prompt history for an assistant.
     * @param  {{id: string} | Assistant} assistant
     * @returns {Promise<PromptSparse[]>}
     * */
    listPrompts: async (assistant) => {
      const { id } = assistant;
      // @ts-ignore - endpoint exists in backend but not yet in generated schema
      const res = await client.fetch("/api/v1/assistants/{id}/prompts/", {
        method: "get",
        params: { path: { id } }
      });
      return /** @type {{items: import('../types/resources').PromptSparse[]}} */ (res).items;
    },

    /**
     * Publish an assistant inside its space
     * @param  {{id: string} | Assistant} assistant
     * @returns {Promise<Assistant>}
     * */
    publish: async (assistant) => {
      const { id } = assistant;
      const res = await client.fetch("/api/v1/assistants/{id}/publish/", {
        method: "post",
        params: {
          path: { id },
          query: { published: true }
        }
      });

      return res;
    },

    /**
     * Unpublish an assistant inside its space
     * @param  {{id: string} | Assistant} assistant
     * @returns {Promise<Assistant>}
     * */
    unpublish: async (assistant) => {
      const { id } = assistant;
      const res = await client.fetch("/api/v1/assistants/{id}/publish/", {
        method: "post",
        params: {
          path: { id },
          query: { published: false }
        }
      });

      return res;
    },

    /**
     * Get all MCP servers associated with an assistant
     * @param {{id: string}} params
     * @returns {Promise<any>}
     * */
    listMCPServers: async ({ id }) => {
      const res = await client.fetch("/api/v1/assistants/{id}/mcp-servers/", {
        method: "get",
        params: {
          path: { id }
        }
      });

      return res;
    },

    /**
     * Add an MCP server to an assistant
     * @param {{assistant: {id: string}, mcpServer: {id: string}}} params
     * @returns {Promise<any>}
     * */
    addMCPServer: async ({ assistant, mcpServer }) => {
      const res = await client.fetch("/api/v1/assistants/{id}/mcp-servers/{mcp_server_id}/", {
        method: "post",
        params: {
          path: {
            id: assistant.id,
            mcp_server_id: mcpServer.id
          }
        }
      });

      return res;
    },

    /**
     * Remove an MCP server from an assistant
     * @param {{assistant: {id: string}, mcpServer: {id: string}}} params
     * @returns {Promise<void>}
     * */
    removeMCPServer: async ({ assistant, mcpServer }) => {
      await client.fetch("/api/v1/assistants/{id}/mcp-servers/{mcp_server_id}/", {
        method: "delete",
        params: {
          path: {
            id: assistant.id,
            mcp_server_id: mcpServer.id
          }
        }
      });
    }
  };
}
