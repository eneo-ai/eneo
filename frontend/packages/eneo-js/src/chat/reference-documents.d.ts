export type McpRefLike = {
  id: string;
  uri: string;
  content?: string | null;
  mime_type?: string | null;
  meta?: Record<string, unknown> | null;
};

export type CitationMerge<T> = {
  /** Id prefixes whose chip must not render. */
  suppressed: Set<string>;
  /**
   * References each surviving chip took over, keyed by the surviving id
   * prefix and in citation order. Their passages belong in that chip's
   * snippet so nothing a suppressed chip would have shown is lost.
   */
  absorbedBy: Map<string, T[]>;
};

export function textDocumentReferences<T extends McpRefLike>(refs: T[]): T[];
export function citedTextDocumentReferences<T extends McpRefLike>(refs: T[], answer: string): T[];
export function mergeAdjacentCitations<T extends McpRefLike>(
  refs: T[],
  answer: string
): CitationMerge<T>;
export function canonicalDocKey(ref: McpRefLike): string;
export function dedupeByDocument<T extends McpRefLike>(refs: T[]): T[];
export function documentNumber(refs: McpRefLike[], ref: McpRefLike): number;
