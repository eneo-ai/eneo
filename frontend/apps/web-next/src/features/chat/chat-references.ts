import type { ChatComposerToken, ChatComposerTrigger } from "@astryxdesign/core/Chat";
import type { ReactNode } from "react";
import type { EneoUIMessage, ToolCallInfo } from "@/lib/chat/types";
import type { MessageResponseProps } from "@/components/ai-elements/message";
import type { AttachedFile } from "./tool-presentation";

/** The composer's editing operations, shared by its toolbar and the page. */
export type ComposerInsert = {
  /** Start a full request after the draft, preserving any selection's contents. */
  startLineAtEnd: () => void;
  /** Puts text at the caret, as typed: a trigger character opens its menu. */
  insertText: (text: string) => void;
  /** Puts a token (a pill) at the caret, as a menu pick does. */
  insertToken: (token: ChatComposerToken) => void;
};

/**
 * What a page lets a conversation refer to (the flow chat's steps and
 * values): a menu the composer opens on a character, pills for the
 * references a question holds, and how an answer's references are drawn.
 */
export type ChatReferences = {
  /** Menus the text field opens as their character is typed. */
  triggers: ChatComposerTrigger[];
  /** The references a sent text holds, as tokens drawn in its place. */
  tokens: (text: string) => ChatComposerToken[];
  /** Readable references in plain-text controls and announcements. */
  plainText?: (text: string) => string;
  /** Turns an answer's references into links the components draw as pills. */
  remarkPlugins: NonNullable<MessageResponseProps["remarkPlugins"]>;
  components: NonNullable<MessageResponseProps["components"]>;
  /** Resolve references used in an approval without changing its arguments. */
  approvalDetails?: (tool: ToolCallInfo, files: readonly AttachedFile[]) => ReactNode;
  /** Optional, read-only view of a complete answer’s final block. */
  answerPreview?: (
    text: string,
    answer: EneoUIMessage,
    previous?: EneoUIMessage
  ) => { before: string; content: ReactNode } | null;
  /** A control above the text field that puts text in it (a "Referera" button). */
  headerActions?: (input: ComposerInsert) => ReactNode;
  /** The composer on screen, as something to insert into; null while there is none. */
  onComposer?: (input: ComposerInsert | null) => void;
};
