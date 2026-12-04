export type McpRefLike = {
  id: string;
  uri: string;
  content?: string | null;
  mime_type?: string | null;
  meta?: Record<string, unknown> | null;
};

export type KnowledgeDocumentLike = { id: string; metadata: { url?: string | null } };
export type DocumentCapture<K, T> = { kind: "knowledge"; ref: K } | { kind: "mcp"; ref: T };
export type CitationDocument<K, T> = {
  key: string;
  primary: DocumentCapture<K, T>;
  captures: [DocumentCapture<K, T>, ...DocumentCapture<K, T>[]];
};
export function knowledgeDocument(reference: McpRefLike): { id: string; url: string | null } | null;
/** The document a tool result belongs to: equal for passages of one document. */
export function toolDocumentKey(reference: McpRefLike): string;
export function messageDocuments<K extends KnowledgeDocumentLike, T extends McpRefLike>(
  message: { answer?: string | null; references?: K[] | null; mcp_tool_references?: T[] | null },
  fallback?: "knowledge" | "all" | "none"
): {
  documents: CitationDocument<K, T>[];
  documentIndex(id: string): number | undefined;
  find(id: string): { source: DocumentCapture<K, T>; index: number } | undefined;
  absorbedBy: Map<string, T[]>;
};
