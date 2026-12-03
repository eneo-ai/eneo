import type { components } from "../types/schema";
import type { ConversationMessage, SSE } from "../types/resources";
import type { AnswerFormat } from "./answer-content.js";

type Schema = components["schemas"];
export type StreamAnswer<F> = F extends AnswerFormat ? Schema["AskChatParts"] : ConversationMessage;
export type ConversationStreamCallbacks<F = undefined> = {
  onFirstChunk?: (data: F extends AnswerFormat ? Schema["AskChatParts"] : SSE.FirstChunk) => void;
  onText?: (data: SSE.Text) => void;
  onCitation?: F extends AnswerFormat ? (data: Schema["SSECitation"]) => void : never;
  onReasoning?: (data: SSE.Reasoning) => void;
  onImage?: (data: SSE.Files) => void;
  onEneoEvent?: (
    data:
      SSE.TokenUsage | (F extends AnswerFormat ? Schema["SSEConsultationParts"] : SSE.Consultation)
  ) => void;
  onToolCall?: (data: SSE.ToolCall) => void;
  onToolCallDelta?: (data: SSE.ToolCallDelta) => void;
  onToolApprovalRequired?: (data: SSE.ToolApprovalRequired) => void;
  onToolApprovalTimeout?: (data: SSE.ToolApprovalTimeout) => void;
  onOpen?: (response: Response) => Promise<void> | void;
};
