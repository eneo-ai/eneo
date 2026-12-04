import { knowledgeDocument, messageDocuments } from "./reference-documents.js";
const HTTP_URL = /^https?:\/\//i;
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

/** @param {import("./widget-sources").SourceMessage} message */
export function messageSources(message) {
  return messageDocuments(message).documents.map(({ primary }) => {
    if (primary.kind === "mcp") return toolSource(primary.ref);
    const { id, metadata } = primary.ref;
    return {
      id,
      title: metadata.title ?? metadata.url ?? "",
      url: metadata.url ?? null,
      document: true
    };
  });
}

/** @param {import("./widget-sources").SourceMessage} message */
export function referenceIndexer(message) {
  const { documentIndex } = messageDocuments(message);
  /** @param {string} id */
  return (id) => documentIndex(id) ?? null;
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
