import type { ConversationMessage } from "../types/resources";
export type WidgetSource = {
  /** Knowledge: the Eneo document id, however it was found; else the reference id. */
  id: string;
  title: string;
  url: string | null;
  /**
   * A document in the assistant's knowledge, which Eneo can look up by id; a
   * source from another tool (an MCP server or capability) has no such
   * reference.
   */
  document: boolean;
};

type SourceMessage = Pick<ConversationMessage, "references" | "answer" | "mcp_tool_references">;
type KnowledgeReference = NonNullable<ConversationMessage["references"]>[number];
type ToolReference = NonNullable<ConversationMessage["mcp_tool_references"]>[number];

export function messageSources(message: SourceMessage): WidgetSource[];
export function referenceIndexer(message: SourceMessage): (citedId: string) => number | null;
export function sourceReferenceText(
  source: Pick<WidgetSource, "id" | "title">,
  appOrigin: string
): string;
