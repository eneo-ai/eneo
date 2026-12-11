/* Copyright (c) 2026 Sundsvalls Kommun */
import { citationMatches, sourceIndex } from "./citation-markers.js";

const HTTP_URL = /^https?:\/\//i;
// A passage from Eneo's knowledge tool names its document in the address.
const KNOWLEDGE_PASSAGE = /^eneo:\/\/info-blob\/([0-9a-f-]{36})(?:#|$)/i;

// One entry per document: a page by its address, anything else by its id.
// Titles are not unique; two uploads named "Riktlinjer.pdf" stay apart.
/** @param {import('./reference-documents').KnowledgeDocumentLike} reference */
function knowledgeKey(reference) {
  return reference.metadata.url ?? reference.id;
}

/** The knowledge document a passage from Eneo's knowledge tool comes from. */
/** @param {import('./reference-documents').McpRefLike} reference */
export function knowledgeDocument(reference) {
  const id = KNOWLEDGE_PASSAGE.exec(reference.uri ?? "")?.[1];
  if (!id) return null;
  const url = reference.meta?.url;
  return { id, url: typeof url === "string" && HTTP_URL.test(url) ? url : null };
}

/** A tool can give the PDF location in metadata or in its link.
 * @param {import('./reference-documents').McpRefLike} reference
 */
export function toolReferencePageRange(reference) {
  const range = reference.meta?.pageRange;
  if (typeof range === "string" && range.trim()) return range.trim();
  const [address = "", fragment] = (reference.uri ?? "").split("#", 2);
  const isPdf =
    /^application\/pdf(?:;|$)/i.test(reference.mime_type ?? "") ||
    /\.pdf$/i.test(address.split("?")[0] ?? "");
  if (!fragment || !isPdf) return null;
  const page = new URLSearchParams(fragment).get("page");
  return page && /^[1-9]\d*$/.test(page) ? page : null;
}

// Use the document address as the base key. An explicit section or page
// range identifies a separate reading. Ordinary retrieval chunks share a key.
/** @param {import('./reference-documents').McpRefLike} reference */
function toolDocumentKey(reference) {
  const document = knowledgeDocument(reference);
  if (document) return document.url ?? document.id;
  const uri = (reference.uri ?? "").split("#")[0] || reference.id;
  const section = reference.meta?.section;
  const pages = toolReferencePageRange(reference);
  return section || pages ? [uri, section ?? "", pages ?? ""].join("|") : uri;
}

/** Assign a single position to each document, in first-citation order. Keep
 * the individual captures for passage previews. Fallback records must have
 * already passed the caller's visibility checks.
 * @template {import('./reference-documents').KnowledgeDocumentLike} K
 * @template {import('./reference-documents').McpRefLike} T
 * @param {{answer?:string|null, references?:K[]|null, mcp_tool_references?:T[]|null}} message
 * @param {"knowledge"|"all"|"none"} [fallback]
 */
export function messageDocuments(message, fallback = "knowledge") {
  /** @typedef {import('./reference-documents').DocumentCapture<K,T>} Capture */
  /** @typedef {import('./reference-documents').CitationDocument<K,T>} Document */
  /** @type {Capture[]} */
  const candidates = [
    ...(message.references ?? []).map((ref) => ({ kind: /** @type {const} */ ("knowledge"), ref })),
    ...(message.mcp_tool_references ?? [])
      .filter((ref) => !ref.mime_type?.startsWith("image/"))
      .map((ref) => ({ kind: /** @type {const} */ ("mcp"), ref }))
  ];
  const ids = candidates.map(({ ref }) => ref.id);
  const keys = candidates.map((source) =>
    source.kind === "knowledge" ? knowledgeKey(source.ref) : toolDocumentKey(source.ref)
  );
  /** @type {Map<string,Document & {index:number}>} */
  const groups = new Map();
  const included = new Set();

  /** @param {number} i */
  function include(i) {
    const source = candidates[i];
    const key = keys[i];
    if (!source || key === undefined || included.has(source.ref.id)) return;
    included.add(source.ref.id);
    const group = groups.get(key);
    if (!group) {
      groups.set(key, { key, index: groups.size, primary: source, captures: [source] });
      return;
    }
    group.captures.push(source);
    if (
      group.primary.kind === "mcp" &&
      (source.kind === "knowledge" ||
        (source.ref.content?.length ?? 0) > (group.primary.ref.content?.length ?? 0))
    ) {
      group.primary = source;
    }
  }

  const answer = message.answer ?? "";
  const occurrences = Array.from(citationMatches(answer), (match) => {
    const i = sourceIndex(match.id, ids);
    include(i);
    const source = candidates[i];
    return { ...match, key: keys[i], passage: source?.kind === "mcp" ? source.ref : undefined };
  });
  if (!groups.size && fallback !== "none") {
    candidates.forEach((source, i) => {
      if (fallback === "all" || source.kind === "knowledge") include(i);
    });
  }
  const { suppressed, absorbedBy } = adjacentPassages(answer, occurrences);
  /** @param {string} id */
  function locate(id) {
    if (suppressed.has(id)) return;
    const i = sourceIndex(id, ids);
    const source = candidates[i];
    const key = keys[i];
    const group = key === undefined ? undefined : groups.get(key);
    if (source && group) return { source, index: group.index };
  }
  return {
    documents: [...groups.values()],
    absorbedBy,
    // A widget can ask for a visible document by its own id rather than by a
    // cited passage from that document. This lookup returns its position only.
    /** @param {string} id */
    documentIndex: (id) => locate(id)?.index,
    /** @param {string} id */
    find(id) {
      const hit = locate(id);
      return hit && included.has(hit.source.ref.id) ? hit : undefined;
    }
  };
}

/**
 * Fold inline citations that would render a chip identical to their neighbour.
 *
 * Citation numbers are per document, so a model citing two passages of the
 * same document back to back ("...API:er. [1] [1]") produces two chips with
 * the same number, indistinguishable to the reader. Runs are detected on the
 * answer text — consecutive inrefs separated by whitespace only — and within a
 * run every citation after the first of a given document folds into that
 * first one. Citing the same document again later in the answer is left alone:
 * it marks a different claim, and its chip stands on its own.
 *
 * A citation is only suppressed when *every* one of its occurrences is
 * redundant, so one that also appears alone somewhere still renders — and is
 * then not absorbed either, since its passage is already reachable.
 */
/** @template T
 * @param {string} answer
 * @param {Array<{id:string,start:number,end:number,key:string|undefined,passage:T|undefined}>} occurrences
 */
function adjacentPassages(answer, occurrences) {
  /** @type {Map<string,string>} */
  const leads = new Map();
  const independent = new Set();
  /** @type {Array<{id:string,lead:string,passage:T}>} */
  const redundant = [];
  let previousEnd = -1;
  for (const { id, start, end, key, passage } of occurrences) {
    if (previousEnd < 0 || answer.slice(previousEnd, start).trim()) leads.clear();
    previousEnd = end;
    const lead = key === undefined ? undefined : leads.get(key);
    if (passage && lead !== undefined) redundant.push({ id, lead, passage });
    else {
      independent.add(id);
      if (key !== undefined && passage) leads.set(key, id);
    }
  }
  /** @type {Set<string>} */
  const suppressed = new Set();
  /** @type {Map<string,T[]>} */
  const absorbedBy = new Map();
  for (const { id, lead, passage } of redundant) {
    if (independent.has(id) || suppressed.has(id)) continue;
    suppressed.add(id);
    absorbedBy.set(lead, [...(absorbedBy.get(lead) ?? []), passage]);
  }
  return { suppressed, absorbedBy };
}
