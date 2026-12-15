/**
 * Shared reader for the conversation SSE protocol (`first_chunk`, `text`,
 * `reasoning`, `image`, `token_usage`, `tool_call`, ...).
 * Used by the signed-in conversations endpoint and the anonymous widget
 * endpoint, which stream the same events from different paths.
 */

import { EneoError } from "../client/client.js";

/**
 * @typedef {Object} ConversationStreamCallbacks
 * @property {(data: import("../types/resources").SSE.FirstChunk) => void} [onFirstChunk]
 * @property {(data: import("../types/resources").SSE.Text) => void} [onText]
 * @property {(data: import("../types/resources").SSE.Reasoning) => void} [onReasoning]
 * @property {(data: import("../types/resources").SSE.Files) => void} [onImage]
 * @property {(data: import("../types/resources").SSE.TokenUsage | import("../types/resources").SSE.Consultation | import("../types/resources").SSE.WidgetSpecialistAnswer) => void} [onEneoEvent]
 * @property {(data: import("../types/resources").SSE.ToolCall) => void} [onToolCall]
 * @property {(data: import("../types/resources").SSE.ToolCallDelta) => void} [onToolCallDelta]
 * @property {(data: import("../types/resources").SSE.ToolApprovalRequired) => void} [onToolApprovalRequired]
 * @property {(data: import("../types/resources").SSE.ToolApprovalTimeout) => void} [onToolApprovalTimeout]
 * @property {(response: Response) => Promise<void> | void} [onOpen]
 */

/**
 * Consume one conversation stream and return the assembled message.
 * @template {import('../types/fetch').EneoStreamingEndpoints} Endpoint
 * @param {import('../client/client').Client} client
 * @param {Endpoint} endpoint
 * @param {import('../types/fetch').EneoStreamArgs<Endpoint>} args
 * @param {ConversationStreamCallbacks | undefined} callbacks
 * @param {AbortController} [abortController]
 * @returns {Promise<import("../types/resources").ConversationMessage>}
 */
export async function readConversationStream(client, endpoint, args, callbacks, abortController) {
  /** @type {import("../types/resources").ConversationMessage} */
  // @ts-expect-error We rely on the fact that the first_chunk event will initialise the response
  let response = {};

  await client.stream(
    endpoint,
    args,
    {
      onOpen: async (res) => {
        await callbacks?.onOpen?.(res);
      },
      onMessage: (ev) => {
        if (ev.data == "") return;
        let data;
        try {
          data = JSON.parse(ev.data);
        } catch (e) {
          return;
        }
        {
          switch (ev.event) {
            case "first_chunk":
              response = data;
              callbacks?.onFirstChunk?.(data);
              break;

            case "text":
              response.answer += data.answer;
              response.references = data.references;
              callbacks?.onText?.(data);
              break;

            case "reasoning":
              callbacks?.onReasoning?.(data);
              break;

            case "image":
              // One event per saved file; an answer may create several.
              response.generated_files = [
                ...(response.generated_files ?? []),
                ...data.generated_files
              ];
              callbacks?.onImage?.(data);
              break;

            case "widget_specialist_answer": {
              const answers = new Map(
                (response.widget_specialist_answers ?? []).map((item) => [item.ordinal, item])
              );
              for (const item of data.widget_specialist_answers) answers.set(item.ordinal, item);
              response.widget_specialist_answers = [...answers.values()].sort(
                (a, b) => a.ordinal - b.ordinal
              );
              callbacks?.onEneoEvent?.({
                ...data,
                widget_specialist_answers: response.widget_specialist_answers
              });
              break;
            }
            case "consultation": {
              const consultations = new Map(
                (response.consultations ?? []).map((item) => [item.id, item])
              );
              for (const item of data.consultations) consultations.set(item.id, item);
              response.consultations = [...consultations.values()].sort(
                (a, b) => a.ordinal - b.ordinal
              );
              callbacks?.onEneoEvent?.(data);
              break;
            }
            case "token_usage":
              callbacks?.onEneoEvent?.(data);
              break;

            case "tool_call":
              callbacks?.onToolCall?.(data);
              break;

            case "tool_call_delta":
              callbacks?.onToolCallDelta?.(data);
              break;

            case "tool_approval_required":
              callbacks?.onToolApprovalRequired?.(data);
              break;

            case "tool_approval_timeout":
              callbacks?.onToolApprovalTimeout?.(data);
              break;

            case "error":
              // The backend reports a failed answer as its own event and then
              // ends the stream normally; surface it so the caller does not
              // treat a truncated answer as a completed one.
              throw new EneoError(
                typeof data.error === "string" && data.error ? data.error : "The answer failed.",
                "SERVER",
                200,
                0,
                {
                  code: typeof data.code === "string" && data.code ? data.code : "stream_error",
                  message: data.error
                }
              );
          }
        }
      }
    },
    abortController
  );

  return response;
}
