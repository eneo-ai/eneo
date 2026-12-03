import { sourceIndex } from "./citation-markers.js";
import {
  canonicalDocKey,
  citedTextDocumentReferences,
  mergeAdjacentCitations,
  textDocumentReferences
} from "./reference-documents.js";
const HTTP_URL = /^https?:\/\//i;
// A passage from Eneo's knowledge tool names its document in the address.
const KNOWLEDGE_PASSAGE = /^eneo:\/\/info-blob\/([0-9a-f-]{36})(?:#|$)/i;

// One entry per document: a page by its address, anything else by its id.
// Titles are not unique; two uploads named "Riktlinjer.pdf" stay apart.
/** @param {import("./widget-sources").KnowledgeReference} reference */
function knowledgeKey(reference) {
  return reference.metadata.url ?? reference.id;
}

/** The knowledge document a passage from Eneo's knowledge tool comes from. */
/** @param {import("./widget-sources").ToolReference} reference */
function knowledgeDocument(reference) {
  const id = KNOWLEDGE_PASSAGE.exec(reference.uri ?? "")?.[1];
  if (!id) return null;
  const url = reference.meta?.url;
  return { id, url: typeof url === "string" && HTTP_URL.test(url) ? url : null };
}

// A tool result from a web page folds into a knowledge source with the same
// address; passages of one document (`#chunk-N`) fold into one entry, and a
// knowledge-tool passage keys like the injected knowledge it could also be.
/** @param {import("./widget-sources").ToolReference} reference */
function toolKey(reference) {
  const document = knowledgeDocument(reference);
  if (document) return document.url ?? document.id;
  const meta = reference.meta ?? {};
  if (meta.section || meta.pageRange) return canonicalDocKey(reference);
  return (reference.uri ?? "").split("#")[0] || reference.id;
}

/** @param {string} uri */
function hostOf(uri) {
  try {
    return new URL(uri).hostname || uri;
  } catch {
    return uri;
  }
}

/** @param {import("./widget-sources").ToolReference} reference */
function toolSource(reference) {
  const uri = reference.uri ?? "";
  const title = reference.meta?.title;
  const document = knowledgeDocument(reference);
  if (document) {
    return {
      id: document.id,
      title: typeof title === "string" && title ? title : (document.url ?? ""),
      url: document.url,
      document: true
    };
  }
  return {
    id: reference.id,
    title: typeof title === "string" && title ? title : hostOf(uri),
    url: HTTP_URL.test(uri) ? uri : null,
    document: false
  };
}

/**
 * Every source the answer can point to, one entry per document: the
 * knowledge added to the question first, then the tool results the answer
 * cites, knowledge searched with the knowledge tool included. Numbering
 * matches the inline citations.
 */
/** @param {import("./widget-sources").SourceMessage} message */
function collect(message) {
  const indexByKey = new Map();
  /** @type {import('./widget-sources').WidgetSource[]} */
  const sources = [];
  /** @param {string} key @param {import("./widget-sources").WidgetSource} source */
  const add = (key, source) => {
    if (indexByKey.has(key)) return;
    indexByKey.set(key, sources.length);
    sources.push(source);
  };
  for (const reference of message.references ?? []) {
    add(knowledgeKey(reference), {
      id: reference.id,
      title: reference.metadata.title ?? reference.metadata.url ?? "",
      url: reference.metadata.url ?? null,
      document: true
    });
  }
  const answer = message.answer ?? "";
  for (const reference of citedTextDocumentReferences(message.mcp_tool_references ?? [], answer)) {
    add(toolKey(reference), toolSource(reference));
  }
  return { sources, indexByKey };
}

/** Sources cited by a message, one entry per document, in citation order. */
/** @param {import("./widget-sources").SourceMessage} message */
export function messageSources(message) {
  return collect(message).sources;
}

/** Map every cited id (incl. duplicates of the same document) to its source index. */
/** @param {import("./widget-sources").SourceMessage} message */
export function referenceIndexer(message) {
  const { indexByKey } = collect(message);
  const tools = textDocumentReferences(message.mcp_tool_references ?? []);
  // A tool citation right beside another one to the same document would
  // repeat its number; the signed-in chat folds it away the same way.
  const { suppressed } = mergeAdjacentCitations(tools, message.answer ?? "");
  const knowledgeRefs = message.references ?? [];
  const candidates = [...knowledgeRefs, ...tools];
  const ids = candidates.map((ref) => ref.id);
  /** @param {string} citedId */
  return (citedId) => {
    const index = sourceIndex(citedId, ids);
    if (index < 0) return null;
    const knowledge = knowledgeRefs[index];
    if (knowledge) return indexByKey.get(knowledgeKey(knowledge)) ?? null;
    if (suppressed.has(citedId)) return null;
    const tool = tools[index - knowledgeRefs.length];
    return tool ? (indexByKey.get(toolKey(tool)) ?? null) : null;
  };
}

/**
 * What a visitor copies for a source without a link: the title plus a link
 * into Eneo that resolves the document for anyone with access to it, so the
 * reference can be forwarded to an administrator as is.
 */
/** @param {Pick<import("./widget-sources").WidgetSource, "id" | "title">} source @param {string} appOrigin */
export function sourceReferenceText(source, appOrigin) {
  return `${source.title} – ${appOrigin}/documents/${source.id}`;
}
