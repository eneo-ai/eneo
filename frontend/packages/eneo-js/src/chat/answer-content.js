import { citationMarker, displayProse } from "./citation-markers.js";

/** @typedef {import("../types/schema").components["schemas"]} Schema */
/** @typedef {NonNullable<Schema["AskChatParts"]["answer_format"]>} AnswerFormat */
/** @type {AnswerFormat} */
export const PARTS_FORMAT = "parts-v1";

/** @template {AnswerFormat | undefined} Format
 * @param {Schema["SessionParts"] | Schema["SessionPublic"]} session
 * @param {Format | undefined} format
 * @returns {Format extends AnswerFormat ? Schema["SessionParts"] : Schema["SessionPublic"]}
 */
export function negotiatedSession(session, format) {
  if (("answer_format" in session ? session.answer_format : undefined) !== format) {
    throw new Error("The server did not confirm the requested answer format");
  }
  return /** @type {Format extends AnswerFormat ? Schema["SessionParts"] : Schema["SessionPublic"]} */ (
    session
  );
}

/** Markdown for the first-party renderers. Only the citation occurrence can make a chip.
 * @param {Schema["AnswerContent"]} content
 */
export function displayAnswer(content) {
  return content.parts
    .map((part) =>
      part.type === "citation" ? citationMarker(part.source_id) : displayProse(part.text)
    )
    .join("");
}

/** @param {{answer_content:Schema["AnswerContent"]} | {answer:string}} message */
export function displayAnswerText(message) {
  return "answer_content" in message ? displayAnswer(message.answer_content) : message.answer;
}

/** @param {Schema["ConsultationParts"] | Schema["ConsultationInfo"]} step
 * @returns {Schema["ConsultationInfo"]}
 */
export function displayConsultation(step) {
  if (!("answer_content" in step)) return step;
  const { answer_content, ...metadata } = step;
  return { ...metadata, answer: displayAnswer(answer_content) };
}

/** Join visible occurrences to their detailed records in first-citation order.
 * @template {{id:string}} Knowledge
 * @template {{id:string, mime_type?:string|null}} Tool
 * @param {Schema["AnswerContent"]} content
 * @param {Knowledge[] | undefined | null} knowledge
 * @param {Tool[]} tools
 */
export function citedRecords(content, knowledge, tools) {
  const documents = new Map((knowledge ?? []).map((ref) => [ref.id, ref]));
  const captures = new Map(tools.map((ref) => [ref.id, ref]));
  const references = [];
  const mcp_tool_references = [];
  for (const source of content.sources) {
    if (source.kind === "knowledge") {
      const doc = documents.get(source.id);
      if (doc) references.push(doc);
    } else {
      const ref = captures.get(source.id);
      if (ref) mcp_tool_references.push(ref);
    }
  }
  mcp_tool_references.push(...tools.filter((ref) => ref.mime_type?.startsWith("image/")));
  return { references, mcp_tool_references };
}

/** @param {Schema["SessionParts"] | Schema["SessionPublic"]} session
 * @returns {Schema["SessionPublic"]}
 */
export function displaySession(session) {
  if (!("answer_format" in session)) return session;
  const { answer_format, messages, ...metadata } = session;
  if (answer_format !== PARTS_FORMAT) throw new Error("Unsupported conversation answer format");
  return {
    ...metadata,
    messages: messages.map(({ answer_content, consultations, ...message }) => {
      return {
        ...message,
        ...citedRecords(answer_content, message.references, message.mcp_tool_references ?? []),
        answer: displayAnswer(answer_content),
        consultations: consultations?.map(displayConsultation)
      };
    })
  };
}

/** Adapt ordered occurrences to the markdown view used by the signed-in chat and widget.
 * @param {import("./stream-types").ConversationStreamCallbacks} callbacks
 * @returns {import("./stream-types").ConversationStreamCallbacks<AnswerFormat | undefined>}
 */
export function displayCallbacks(callbacks) {
  /** @type {import("../types/resources").SSE.Text["references"]} */
  let references = [];
  return {
    ...callbacks,
    onFirstChunk: (data) => {
      if (!("answer_content" in data)) {
        callbacks.onFirstChunk?.(data);
        return;
      }
      const { answer_content, consultations, ...metadata } = data;
      callbacks.onFirstChunk?.({
        ...metadata,
        answer: displayAnswer(answer_content),
        consultations: consultations?.map(displayConsultation)
      });
    },
    onText: (event) => {
      references = event.references;
      callbacks.onText?.({ ...event, answer: displayProse(event.answer) });
    },
    onCitation: (event) =>
      callbacks.onText?.({
        session_id: event.session_id,
        references,
        answer: citationMarker(event.source_id)
      }),
    onEneoEvent: (event) => {
      if ("consultations" in event)
        callbacks.onEneoEvent?.({
          ...event,
          consultations: event.consultations.map(displayConsultation)
        });
      else callbacks.onEneoEvent?.(event);
    }
  };
}
