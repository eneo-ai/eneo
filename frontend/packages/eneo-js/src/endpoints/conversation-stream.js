/**
 * Shared reader for the conversation SSE protocol (`first_chunk`, `text`,
 * `reasoning`, `image`, `token_usage`, `tool_call`, ...).
 * Used by the signed-in conversations endpoint and the anonymous widget
 * endpoint, which stream the same events from different paths.
 */

import { citedRecords } from "../chat/answer-content.js";
import { EneoError } from "../client/client.js";

/**
 * @template {import("../chat/answer-content.js").AnswerFormat | undefined} [Format=undefined]
 * @typedef {import("../chat/stream-types").ConversationStreamCallbacks<Format>} ConversationStreamCallbacks
 */

/**
 * Consume one conversation stream and return the assembled message.
 * @template {import("../chat/answer-content.js").AnswerFormat | undefined} [Format=undefined]
 * @param {import('../client/client').Client} client
 * @param {Parameters<import('../client/client').Client["stream"]>[0]} endpoint
 * @param {Parameters<import('../client/client').Client["stream"]>[1]} args
 * @param {ConversationStreamCallbacks<Format> | undefined} callbacks
 * @param {AbortController} [abortController]
 * @param {Format} [answerFormat]
 * @returns {Promise<import("../chat/stream-types").StreamAnswer<Format>>}
 */
export async function readConversationStream(
  client,
  endpoint,
  args,
  callbacks,
  abortController,
  answerFormat
) {
  /** @type {import("../chat/stream-types").StreamAnswer<undefined> | import("../chat/stream-types").StreamAnswer<"parts-v1"> | undefined} */
  let response;
  /** @type {Map<string, import("../types/resources").McpToolReference>} */
  const captured = new Map();

  /** @param {import("../types/resources").McpToolReference[] | undefined} refs */
  function remember(refs) {
    for (const ref of refs ?? []) captured.set(ref.id, ref);
  }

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
              if ((data.answer_format ?? undefined) !== answerFormat) {
                throw new Error("The server did not confirm the requested answer format");
              }
              response = data;
              if (answerFormat) remember(data.mcp_tool_references);
              callbacks?.onFirstChunk?.(data);
              break;

            case "text":
              if (!response) throw new Error("Missing first_chunk before text");
              if ("answer_content" in response) {
                if (data.answer) {
                  const tail = response.answer_content.parts.at(-1);
                  if (tail?.type === "text") tail.text += data.answer;
                  else response.answer_content.parts.push({ type: "text", text: data.answer });
                }
              } else response.answer += data.answer;
              response.references = data.references;
              callbacks?.onText?.(data);
              break;

            case "citation":
              if (response && "answer_content" in response) {
                response.answer_content.parts.push({ type: "citation", source_id: data.source_id });
                if (data.source) response.answer_content.sources.push(data.source);
                callbacks?.onCitation?.(data);
              }
              break;
            case "reasoning":
              callbacks?.onReasoning?.(data);
              break;

            case "image":
              // One event per saved file; an answer may create several.
              if (!response) throw new Error("Missing first_chunk before image");
              response.generated_files = [
                ...(response.generated_files ?? []),
                ...data.generated_files
              ];
              callbacks?.onImage?.(data);
              break;

            case "consultation": {
              if (!response) throw new Error("Missing first_chunk before consultation");
              if ("answer_content" in response) {
                /** @type {import("../types/schema").components["schemas"]["SSEConsultationParts"]} */
                const update = data;
                response.consultations = mergeConsultations(
                  response.consultations ?? [],
                  update.consultations
                );
              } else {
                /** @type {import("../types/resources").SSE.Consultation} */
                const update = data;
                response.consultations = mergeConsultations(
                  response.consultations ?? [],
                  update.consultations
                );
              }
              callbacks?.onEneoEvent?.(data);
              break;
            }
            case "token_usage":
              callbacks?.onEneoEvent?.(data);
              break;

            case "tool_call":
              if (answerFormat) remember(data.mcp_tool_references);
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

  if (!response) throw new Error("Missing first_chunk in conversation stream");
  if ("answer_content" in response) {
    Object.assign(
      response,
      citedRecords(response.answer_content, response.references, [...captured.values()])
    );
  }
  // The handshake ties the response shape to the option at runtime.
  return /** @type {import("../chat/stream-types").StreamAnswer<Format>} */ (response);
}

/** @template {{ id: string, ordinal: number }} T
 * @param {T[]} previous
 * @param {T[]} updates
 */
function mergeConsultations(previous, updates) {
  const byId = new Map(previous.map((item) => [item.id, item]));
  for (const item of updates) byId.set(item.id, item);
  return [...byId.values()].sort((a, b) => a.ordinal - b.ordinal);
}
