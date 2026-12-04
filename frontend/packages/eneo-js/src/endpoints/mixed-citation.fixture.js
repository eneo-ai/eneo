import { displayAnswer } from "../chat/answer-content.js";

const handbook = {
  id: "aaaaaaaa-1111-4111-8111-111111111111",
  metadata: {
    title: "Handboken",
    url: "https://example.test/handbok",
    embedding_model_id: "cccccccc-1111-4111-8111-111111111111",
    size: 42
  },
  original_available: true
};
const report = {
  id: "bbbbbbbb-1111-4111-8111-111111111111",
  uri: "https://example.test/rapport",
  mime_type: "text/plain",
  meta: { title: "Rapporten", sourceType: "web-search" },
  content: "Rapportens utdrag."
};

/** @type {import("../types/schema").components["schemas"]["AnswerContent"]} */
export const mixedAnswer = {
  parts: [
    { type: "text", text: "Först " },
    { type: "citation", source_id: report.id },
    { type: "text", text: " sedan " },
    { type: "citation", source_id: handbook.id },
    { type: "text", text: " och igen " },
    { type: "citation", source_id: report.id }
  ],
  sources: [
    { id: report.id, kind: "mcp", title: report.meta.title },
    { id: handbook.id, kind: "knowledge", title: handbook.metadata.title }
  ]
};
export const mixedMessage = {
  answer: displayAnswer(mixedAnswer),
  references: [handbook],
  mcp_tool_references: [report]
};
