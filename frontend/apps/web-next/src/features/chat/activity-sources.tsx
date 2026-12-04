import { ExternalLink, FileText, Globe2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useState } from "react";
import { BlobPreviewDialog } from "@/features/knowledge/blobs";
import { cn } from "@/lib/utils";
import type { ActivitySource } from "./activity";
import { McpSnippetButton, type SourceChip } from "./message-parts";

/**
 * A cited knowledge document: its title opens the document's text in the
 * knowledge tab's viewer, with the text to download and the original where
 * the document keeps one (the viewer asks the backend).
 */
function DocumentSourceButton({
  title,
  blob,
  className
}: {
  title: string;
  blob: NonNullable<SourceChip["infoBlob"]>;
  className: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        className={className}
      >
        {title}
      </button>
      {open && (
        <BlobPreviewDialog
          blob={{ id: blob.id, metadata: { title } }}
          properties={blob.properties}
          open={open}
          onOpenChange={setOpen}
        />
      )}
    </>
  );
}

/** Focus target for the capture at this 1-based position in the answer. */
export function sourceAnchorId(messageId: string, number: number): string {
  return `${messageId}-source-${number}`;
}

/** Where a source comes from, one line: "Utdrag 2 · Upphandling · s. 4–6". */
export function sourceMeta(source: ActivitySource, t: ReturnType<typeof useTranslations>): string {
  return [
    source.mcpSnippet?.excerptNumber
      ? t("chat_source_excerpt", { number: source.mcpSnippet.excerptNumber })
      : null,
    source.origin,
    source.viaSpecialist ? t("reference_via_specialist", { name: source.viaSpecialist }) : null,
    source.pageRange ? t("mcp_resource_page_range", { pageRange: source.pageRange }) : null
  ]
    .filter(Boolean)
    .join(" · ");
}

function excerptPreview(source: ActivitySource): string | null {
  const content = source.mcpSnippet?.excerptNumber
    ? source.mcpSnippet.content?.replace(/\s+/g, " ").trim()
    : null;
  if (!content) return null;
  if (content.length <= 180) return content;
  const wordBoundary = content.lastIndexOf(" ", 180);
  return `${content.slice(0, wordBoundary > 80 ? wordBoundary : 180).trimEnd()}…`;
}

/**
 * The Aktivitet panel's Källor tab: an answer's numbered sources with where
 * they come from. Each source can take focus (`sourceAnchorId`): the panel
 * moves it to the source a citation opened it on.
 */
export function SourceList({
  messageId,
  sources
}: {
  messageId: string;
  sources: ActivitySource[];
}) {
  const t = useTranslations();

  if (sources.length === 0) {
    return <p className="text-ax-text-secondary px-1 text-[13px]">{t("chat_no_sources_found")}</p>;
  }

  return (
    <ol className="flex flex-col gap-2">
      {sources.map((source, index) => {
        const number = index + 1;
        return (
          <li
            key={source.key}
            id={sourceAnchorId(messageId, source.captureIndex + 1)}
            tabIndex={-1}
            className="bg-ax-card border-ax-border focus-visible:outline-ring rounded-ax-container focus:bg-ax-selected flex gap-3 border p-3 focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            <span
              aria-hidden="true"
              className="bg-ax-accent-muted text-ax-text-accent rounded-ax-element flex size-8 shrink-0 items-center justify-center text-xs font-bold tabular-nums"
            >
              {number}
            </span>
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <span className="sr-only">{t("chat_source_number", { number })}</span>
              {[source, ...(source.otherPassages ?? [])].map((source, passageIndex) => {
                const Icon = source.url ? Globe2 : FileText;
                const meta = sourceMeta(source, t);
                const preview = excerptPreview(source);
                const titleClass =
                  "focus-visible:outline-ring rounded-ax-inner min-h-6 text-left text-[13px] leading-snug font-medium break-words focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11";
                return (
                  <div
                    key={source.sourceId}
                    id={
                      passageIndex ? sourceAnchorId(messageId, source.captureIndex + 1) : undefined
                    }
                    tabIndex={passageIndex ? -1 : undefined}
                    className="focus-visible:outline-ring rounded-ax-inner flex min-w-0 flex-col gap-1 focus-visible:outline-2"
                  >
                    <span className="flex min-w-0 items-start gap-1.5">
                      <Icon
                        aria-hidden="true"
                        className="text-ax-text-secondary mt-px size-4 shrink-0"
                      />
                      {source.url ? (
                        <a
                          href={source.url}
                          target="_blank"
                          rel="noreferrer"
                          className={cn(titleClass, "hover:underline")}
                        >
                          {source.title}
                          <ExternalLink
                            aria-hidden="true"
                            className="ms-1 inline size-3 align-[-1px]"
                          />
                          <span className="sr-only"> {t("chat_opens_in_new_tab")}</span>
                        </a>
                      ) : source.mcpSnippet ? (
                        <McpSnippetButton
                          source={source}
                          snippet={source.mcpSnippet}
                          className={cn(titleClass, "hover:underline")}
                        />
                      ) : source.infoBlob ? (
                        <DocumentSourceButton
                          title={source.title}
                          blob={source.infoBlob}
                          className={cn(titleClass, "hover:underline")}
                        />
                      ) : (
                        <span className="text-[13px] leading-snug font-medium break-words">
                          {source.title}
                        </span>
                      )}
                    </span>
                    {meta && (
                      <span className="text-ax-text-secondary ps-[22px] text-xs">{meta}</span>
                    )}
                    {preview && (
                      <span className="text-ax-text-secondary ps-[22px] text-xs leading-relaxed break-words">
                        {preview}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
