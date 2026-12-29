import { Button as AxButton } from "@astryxdesign/core/Button";
import { HStack, Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { Skeleton } from "@astryxdesign/core/Skeleton";
import { ExternalLink, ShieldAlert, ShieldCheck, ShieldX } from "lucide-react";
import { useLocale, useTranslations } from "use-intl";
import { useId, useRef, useState } from "react";
import { ANSWER_TEXT_CLASS, MessageResponse } from "@/components/ai-elements/message";
import { Dialog, DialogHeader } from "@/components/astryx/dialog";
import { SourceMetadataList, type SourceMetadataEntry } from "@/features/knowledge/source-metadata";
import type { Schema } from "@/lib/api/models";
import { asString, hostOf } from "@/lib/chat/metadata";
import type { EneoUIMessage, SessionData, ToolApprovalData } from "@/lib/chat/types";
import { sanitizeImageSrc, sanitizeWebHref } from "@/lib/safe-url";
import { cn } from "@/lib/utils";
import { FileTypeTile, useSignedUrl } from "./attachments";
import {
  pendingTools,
  ToolArguments,
  toolDecision,
  toolLabel,
  useToolApprovals
} from "./tool-approvals";
import { fileExtension, formatBytes } from "@/lib/format";

type Part = EneoUIMessage["parts"][number];
type McpToolReference = Schema<"McpToolReferencePublic">;

export type McpSnippetSource = {
  uri: string;
  content?: string | null;
  pageRange?: string | null;
  section?: string | null;
  excerptNumber?: number;
  /** A SharePoint document's columns. */
  properties?: SourceMetadataEntry[];
  omittedProperties?: number;
};

export type SourceChip = {
  key: string;
  title: string;
  url?: string;
  sourceId: string;
  mcpSnippet?: McpSnippetSource;
  /** A knowledge document: its info blob, which the Källor tab opens in the blob viewer. */
  infoBlob?: { id: string; properties: Schema<"SourceMetadataEntry">[] };
};

type McpMeta = {
  sourceType?: unknown;
  title?: unknown;
  pageRange?: unknown;
  section?: unknown;
  source_metadata?: unknown;
  source_metadata_omitted?: unknown;
  info_blob_id?: unknown;
};

function mcpMeta(ref: McpToolReference): McpMeta {
  return (ref.meta ?? {}) as McpMeta;
}

function mcpReferenceTitle(ref: McpToolReference): string {
  const title = asString(mcpMeta(ref).title);
  if (title) return title;
  if (ref.uri.startsWith("eneo://info-blob/") && ref.content) {
    const headerTitle = /^Title: ([^\r\n]+)\r?\n/.exec(ref.content)?.[1];
    if (headerTitle) return headerTitle;
  }
  return hostOf(ref.uri) ?? ref.uri;
}

function mcpSourceLabel(ref: McpToolReference): string {
  const meta = mcpMeta(ref);
  const title = mcpReferenceTitle(ref);
  const section = asString(meta.section);
  return section ? `${title} -> ${section}` : title;
}

function isMcpImageReference(ref: McpToolReference): boolean {
  return (ref.mime_type ?? "").startsWith("image/");
}

/** Any MCP server can send an Eneo URI with its own metadata. */
function isSourceMetadataEntry(entry: unknown): entry is SourceMetadataEntry {
  const { name, label, value } = (entry ?? {}) as Record<string, unknown>;
  return [name, label, ...(Array.isArray(value) ? value : [value])].every(
    (text) => typeof text === "string"
  );
}

/**
 * The server puts a single ID line after the title and properties. Match
 * the URI independently of metadata. Older stored headers allowed blank
 * lines and even a different document_id in a multiline column value.
 */
function knowledgePassage(ref: McpToolReference, documentId: string): McpToolReference["content"] {
  const { content } = ref;
  if (!content?.startsWith("Title: ")) return content;
  for (const boundary of content.matchAll(/^document_id: ([^\r\n]+)\r?\n\r?\n/gm)) {
    if (boundary[1] === documentId) return content.slice(boundary.index + boundary[0].length);
  }
  // Some older search results were saved with only part of the header.
  // Never present that as a passage. Directly injected text has no header.
  const meta = mcpMeta(ref);
  if (
    ref.uri.includes("#chunk-") &&
    meta.info_blob_id === documentId &&
    typeof meta.title === "string" &&
    content.startsWith(`Title: ${meta.title}\n`)
  ) {
    return null;
  }
  return content;
}

function mcpSnippet(ref: McpToolReference): McpSnippetSource {
  const meta = mcpMeta(ref);
  const snippet: McpSnippetSource = {
    uri: ref.uri,
    content: ref.content,
    pageRange: asString(meta.pageRange),
    section: asString(meta.section)
  };
  const match = /^eneo:\/\/info-blob\/([^/#?\s]+)(?:#chunk-(\d+))?$/.exec(ref.uri);
  if (!match?.[1]) return snippet;
  snippet.content = knowledgePassage(ref, match[1]);
  const chunk = Number(match[2]);
  if (Number.isSafeInteger(chunk + 1)) snippet.excerptNumber = chunk + 1;
  if (Array.isArray(meta.source_metadata)) {
    const properties = meta.source_metadata.filter(isSourceMetadataEntry);
    if (properties.length) snippet.properties = properties;
  }
  const omitted = meta.source_metadata_omitted;
  if (typeof omitted === "number" && Number.isSafeInteger(omitted) && omitted > 0) {
    snippet.omittedProperties = omitted;
  }
  return snippet;
}

export function sessionDataFromParts(parts: Part[]): SessionData | null {
  const session = parts.find((part) => part.type === "data-session");
  return session?.type === "data-session" ? session.data : null;
}

export function answeringAssistantFromParts(parts: Part[]): SessionData["answering_assistant"] {
  return sessionDataFromParts(parts)?.answering_assistant ?? null;
}

function webReferencesFromParts(parts: Part[]): SessionData["web_search_references"] {
  return sessionDataFromParts(parts)?.web_search_references ?? [];
}

function addMcpReferences(
  seen: Set<string>,
  target: McpToolReference[],
  references?: McpToolReference[] | null
) {
  for (const reference of references ?? []) {
    if (!reference?.id || seen.has(reference.id)) continue;
    seen.add(reference.id);
    target.push(reference);
  }
}

export function mcpReferencesFromParts(
  parts: Part[],
  metadataReferences?: McpToolReference[]
): McpToolReference[] {
  const seen = new Set<string>();
  const references: McpToolReference[] = [];
  addMcpReferences(seen, references, sessionDataFromParts(parts)?.mcp_tool_references);
  for (const part of parts) {
    if (part.type === "data-mcp-tool-references") {
      addMcpReferences(seen, references, part.data.mcp_tool_references);
    }
  }
  addMcpReferences(seen, references, metadataReferences);
  return references;
}

/** Merge a message's knowledge documents and web references into one ordered list. */
export function mergeSources(
  parts: Part[],
  webReferences?: { id: string; title: string; url: string }[],
  mcpReferences: McpToolReference[] = []
): SourceChip[] {
  const docs: SourceChip[] = parts
    .filter((part) => part.type === "source-document")
    .map((source) => {
      const eneo = (source.providerMetadata?.eneo ?? {}) as {
        metadata?: { url?: string | null };
        source_metadata?: Schema<"SourceMetadataEntry">[] | null;
      };
      const url = eneo.metadata?.url;
      return {
        key: `doc-${source.sourceId}`,
        title: source.title || source.sourceId,
        // A document's stored url is whatever its editor wrote; only http(s) links out.
        url: sanitizeWebHref(url),
        sourceId: source.sourceId,
        infoBlob: { id: source.sourceId, properties: eneo.source_metadata ?? [] }
      };
    });
  const web: SourceChip[] = [...webReferencesFromParts(parts), ...(webReferences ?? [])].map(
    (ref) => ({
      key: `web-${ref.id}`,
      title: ref.title || ref.url,
      url: sanitizeWebHref(ref.url),
      sourceId: ref.id
    })
  );
  const mcp: SourceChip[] = mcpReferences
    .filter((ref) => !isMcpImageReference(ref))
    .map((ref) => {
      const meta = mcpMeta(ref);
      const sourceType = asString(meta.sourceType);
      const externalUrl =
        sourceType === "crawl-page" || sourceType === "web-search"
          ? sanitizeWebHref(ref.uri)
          : undefined;
      return {
        key: `mcp-${ref.id}`,
        title: mcpSourceLabel(ref),
        url: externalUrl,
        sourceId: ref.id,
        mcpSnippet: externalUrl ? undefined : mcpSnippet(ref)
      };
    });
  return [...docs, ...web, ...mcp];
}

/**
 * A source's title as a button that shows the MCP resource's snippet (content,
 * section, page range) in an Astryx Dialog.
 */
export function McpSnippetButton({
  source,
  snippet,
  className
}: {
  source: SourceChip;
  snippet: McpSnippetSource;
  className?: string;
}) {
  const t = useTranslations();
  const excerptLabel = snippet.excerptNumber
    ? t("chat_source_excerpt", { number: snippet.excerptNumber })
    : null;
  const externalHref = sanitizeWebHref(snippet.uri);
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className={className}
      >
        {source.title}
        {excerptLabel && <span className="sr-only"> {excerptLabel}</span>}
      </button>
      <Dialog
        isOpen={open}
        onOpenChange={setOpen}
        triggerRef={triggerRef}
        width={672}
        maxHeight="85dvh"
      >
        <Layout
          header={
            <DialogHeader
              title={excerptLabel ? `${source.title} · ${excerptLabel}` : source.title}
              subtitle={t("mcp_resource_snippet_description", { title: source.title })}
              onOpenChange={setOpen}
            />
          }
          content={
            <LayoutContent>
              {(snippet.section || snippet.pageRange) && (
                <p className="text-ax-text-secondary mb-3 text-sm">
                  {snippet.section}
                  {snippet.section && snippet.pageRange ? " · " : null}
                  {snippet.pageRange
                    ? t("mcp_resource_page_range", { pageRange: snippet.pageRange })
                    : null}
                </p>
              )}
              {snippet.properties && (
                <div className="mb-3">
                  <SourceMetadataList entries={snippet.properties} />
                </div>
              )}
              {snippet.omittedProperties && (
                <p className="text-ax-text-secondary mb-3 text-sm">
                  {t("chat_source_omitted_properties", { count: snippet.omittedProperties })}
                </p>
              )}
              {snippet.content ? (
                // At its default, the full height, the text would leave an empty stretch
                // to scroll below what is shown above it.
                <MessageResponse className={cn(ANSWER_TEXT_CLASS, "h-auto")}>
                  {snippet.content}
                </MessageResponse>
              ) : (
                <p className="text-ax-text-secondary text-sm italic">
                  {snippet.excerptNumber
                    ? t("chat_source_excerpt_unavailable")
                    : t("mcp_resource_unknown_source")}
                </p>
              )}
            </LayoutContent>
          }
          footer={
            <LayoutFooter>
              <HStack gap={2} hAlign="end">
                {externalHref && (
                  <AxButton
                    label={t("mcp_resource_open_external")}
                    variant="secondary"
                    icon={<ExternalLink aria-hidden="true" className="size-4" />}
                    href={externalHref}
                    target="_blank"
                    rel="noreferrer"
                  />
                )}
                <AxButton label={t("done")} variant="primary" onClick={() => setOpen(false)} />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>
    </>
  );
}

/**
 * MCP tool approval card for the data-tool-approval part. Each tool shows
 * what it is and what it will be given (decision 12), and can be approved or
 * denied on its own; "Godkänn alla" / "Avvisa alla" appear when more than one
 * is still pending. Decisions come from the chat view's one owner
 * (tool-approvals.tsx), which the phone's decision bar shares, and stay on the
 * card as a record.
 */
export function ToolApprovalCard({ data }: { data: ToolApprovalData }) {
  const t = useTranslations();
  const headingId = useId();
  const { decisions, running, decide, barApprovalId } = useToolApprovals();
  // On a phone the decision bar asks (decision 26): the card shows what is
  // asked and records the answer, without a second set of buttons.
  const asksHere = barApprovalId !== data.approval_id;
  const timedOut = data.status === "timeout_denied";
  const pending = pendingTools(data, decisions);
  const send = (control: string, items: { tool_call_id: string; approved: boolean }[]) =>
    decide(data.approval_id, control, items);
  const decideAll = (approved: boolean) =>
    send(
      approved ? "accept-all" : "deny-all",
      pending.map((tool) => ({ tool_call_id: tool.tool_call_id ?? "", approved }))
    );

  return (
    <section
      aria-labelledby={headingId}
      className="border-ax-border bg-ax-card rounded-ax-container flex w-full flex-col gap-3 border p-3.5 font-sans"
    >
      <div className="flex items-start gap-2.5">
        <ShieldAlert aria-hidden="true" className="text-ax-warning mt-0.5 size-4 shrink-0" />
        <div className="flex min-w-0 flex-col gap-0.5">
          <h3 id={headingId} className="text-[13.5px] font-semibold">
            {pending.length > 0 ? t("chat_tool_awaiting_approval") : t("chat_tool_approval_record")}
          </h3>
          {pending.length > 0 && asksHere && (
            <p className="text-ax-text-secondary text-[13px]">{t("chat_tool_approval_hint")}</p>
          )}
        </div>
      </div>
      <ul className="flex flex-col gap-1.5">
        {data.tools.map((tool, index) => {
          const decision = toolDecision(tool, data, decisions);
          const name = toolLabel(tool);
          const titled = Boolean(tool.title?.trim());
          return (
            <li
              key={tool.tool_call_id ?? index}
              className="bg-ax-muted rounded-ax-element flex flex-col gap-1.5 px-2.5 py-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="flex min-w-0 flex-col">
                  <span
                    className={cn(
                      "min-w-0 break-all",
                      titled ? "text-[13.5px] font-medium" : "font-mono text-xs"
                    )}
                  >
                    {name}
                  </span>
                  {titled && (
                    <span className="text-ax-text-secondary font-mono text-xs break-all">
                      {tool.server_name}/{tool.tool_name}
                    </span>
                  )}
                </span>
                {timedOut ? (
                  <span className="text-ax-text-secondary flex items-center gap-1 text-xs font-medium">
                    <ShieldX aria-hidden="true" className="size-3.5" />
                    {t("chat_tool_approval_timed_out")}
                  </span>
                ) : decision ? (
                  <span
                    className={cn(
                      "flex items-center gap-1 text-xs font-medium",
                      decision === "approved" ? "text-ax-success" : "text-ax-error"
                    )}
                  >
                    {decision === "approved" ? (
                      <ShieldCheck aria-hidden="true" className="size-3.5" />
                    ) : (
                      <ShieldX aria-hidden="true" className="size-3.5" />
                    )}
                    {decision === "approved" ? t("chat_tool_approved") : t("chat_tool_denied")}
                  </span>
                ) : !asksHere ? null : (
                  // Astryx Button names itself from `label` (aria-label) and shows
                  // the children: each button names its tool, the text stays short.
                  <span className="flex gap-1.5">
                    <AxButton
                      label={t("chat_tool_accept_named", { tool: name })}
                      variant="primary"
                      size="sm"
                      isLoading={running === `accept:${tool.tool_call_id}`}
                      isInterruptible
                      onClick={() =>
                        send(`accept:${tool.tool_call_id}`, [
                          { tool_call_id: tool.tool_call_id ?? "", approved: true }
                        ])
                      }
                    >
                      {t("tool_accept")}
                    </AxButton>
                    <AxButton
                      label={t("chat_tool_deny_named", { tool: name })}
                      variant="secondary"
                      size="sm"
                      isLoading={running === `deny:${tool.tool_call_id}`}
                      isInterruptible
                      onClick={() =>
                        send(`deny:${tool.tool_call_id}`, [
                          { tool_call_id: tool.tool_call_id ?? "", approved: false }
                        ])
                      }
                    >
                      {t("tool_deny")}
                    </AxButton>
                  </span>
                )}
              </div>
              {!decision && !timedOut && <ToolArguments tool={tool} />}
            </li>
          );
        })}
      </ul>
      {asksHere && pending.length > 1 && (
        <div className="flex flex-wrap gap-2">
          <AxButton
            label={t("tool_accept_all", { count: pending.length })}
            variant="primary"
            size="sm"
            isLoading={running === "accept-all"}
            isInterruptible
            onClick={() => decideAll(true)}
          />
          <AxButton
            label={t("tool_deny_all")}
            variant="secondary"
            size="sm"
            isLoading={running === "deny-all"}
            isInterruptible
            onClick={() => decideAll(false)}
          />
        </div>
      )}
    </section>
  );
}

/** The square an extracted picture is shown in: its whole picture, never cropped. */
const THUMBNAIL_CLASS = "size-20";

/**
 * An image attached to or generated by a message, loaded inline. As a
 * thumbnail it is a small square that holds the whole picture.
 */
export function InlineImage({
  file,
  thumbnail = false
}: {
  file: Pick<Schema<"FilePublic">, "id" | "name">;
  thumbnail?: boolean;
}) {
  const { url, error, resign } = useSignedUrl(file.id);
  const t = useTranslations();

  if (error)
    return (
      <span className="text-muted-foreground text-sm">{t("attachment_error_loading_content")}</span>
    );
  if (!url) {
    return (
      <span className={cn("block max-w-full", thumbnail ? THUMBNAIL_CLASS : "h-40 w-56")}>
        <Skeleton radius={3} />
      </span>
    );
  }
  return (
    <img
      src={url}
      alt={file.name}
      onError={resign}
      className={cn(
        "border-ax-border rounded-ax-container border",
        thumbnail ? `${THUMBNAIL_CLASS} bg-ax-muted object-contain` : "max-h-96"
      )}
    />
  );
}

/** A file as a compact token: coloured type tile, name, type and size. */
export function FileTokenBody({
  name,
  mimetype,
  size
}: {
  name: string;
  mimetype: string;
  size?: number | null;
}) {
  const locale = useLocale();
  const detail = [fileExtension(name), size ? formatBytes(size, locale) : ""]
    .filter(Boolean)
    .join(" · ");
  return (
    <>
      <FileTypeTile mimetype={mimetype} size="sm" />
      <span className="min-w-0 truncate font-semibold">{name}</span>
      {detail && <span className="text-ax-text-secondary shrink-0 tabular-nums">{detail}</span>}
    </>
  );
}

/** The 32 px chip a file is shown as, beside a message or in the composer. */
export const FILE_CHIP_CLASS =
  "border-ax-border bg-ax-surface flex h-8 max-w-full min-w-0 items-center gap-2 rounded-ax-element border py-0 ps-1 pe-2.5 text-[12.5px] pointer-coarse:h-11";

/** A file chip that does something when pressed: opens, downloads. */
export const FILE_TOKEN_CLASS = `${FILE_CHIP_CLASS} focus-visible:outline-ring transition-colors hover:bg-ax-hover focus-visible:outline-2 focus-visible:outline-offset-2`;

/** Display-only image references returned from MCP resource_link blocks. */
export function McpImageStrip({ references }: { references: McpToolReference[] }) {
  const images = references
    .filter(isMcpImageReference)
    .map((reference) => ({
      reference,
      src: sanitizeImageSrc(reference.uri),
      title: mcpReferenceTitle(reference)
    }))
    .filter((image): image is { reference: McpToolReference; src: string; title: string } =>
      Boolean(image.src)
    );

  if (images.length === 0) return null;

  return (
    <div className="flex flex-wrap gap-2 pt-2">
      {images.map(({ reference, src, title }) => (
        <div
          key={reference.id}
          className="border-ax-border rounded-ax-container shadow-ax-low max-w-80 overflow-hidden border"
        >
          <img src={src} alt={title} className="max-h-96 w-auto object-contain" />
        </div>
      ))}
    </div>
  );
}
