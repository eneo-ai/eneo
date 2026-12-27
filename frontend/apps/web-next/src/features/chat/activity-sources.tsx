import { ExternalLink, FileText, Globe2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useRef, useState } from "react";
import { BlobPreviewDialog } from "@/features/knowledge/blobs";
import { useFocusRescue } from "@/lib/focus-rescue";
import { cn } from "@/lib/utils";
import type { ActivitySource } from "./activity";
import { McpSnippetDialog } from "./message-parts";

/** Id of the source entry that inline citation N (1-based) opens. */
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
 * moves it to the source a citation opened it on. The title of an excerpt or
 * a knowledge document opens its text in a dialog; the document's has the text
 * to download and the original where the document keeps one.
 *
 * The dialog belongs to the list and not to the source's row. A row goes when
 * the answer turns out not to cite the source, and what somebody is reading
 * must not close for that.
 */
export function SourceList({
  messageId,
  sources
}: {
  messageId: string;
  sources: ActivitySource[];
}) {
  const [opened, setOpened] = useState<ActivitySource | null>(null);
  const [isOpen, setIsOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  return (
    <>
      <SourceRows
        messageId={messageId}
        sources={sources}
        onOpen={(source, trigger) => {
          triggerRef.current = trigger;
          setOpened(source);
          setIsOpen(true);
        }}
      />
      {opened?.mcpSnippet ? (
        <McpSnippetDialog
          key={opened.key}
          title={opened.title}
          snippet={opened.mcpSnippet}
          open={isOpen}
          onOpenChange={setIsOpen}
          triggerRef={triggerRef}
        />
      ) : opened?.infoBlob ? (
        <BlobPreviewDialog
          key={opened.key}
          blob={{ id: opened.infoBlob.id, metadata: { title: opened.title } }}
          properties={opened.infoBlob.properties}
          open={isOpen}
          onOpenChange={setIsOpen}
        />
      ) : null}
    </>
  );
}

function SourceRows({
  messageId,
  sources,
  onOpen
}: {
  messageId: string;
  sources: ActivitySource[];
  onOpen: (source: ActivitySource, trigger: HTMLButtonElement) => void;
}) {
  const t = useTranslations();
  const rescueFocus = useFocusRescue();
  // Runs its cleanup just before the row leaves the page.
  const rowRef = useCallback(
    (row: HTMLLIElement | null) => () => {
      if (row?.contains(document.activeElement)) {
        rescueFocus(row.closest<HTMLElement>('[role="tabpanel"]'));
      }
    },
    [rescueFocus]
  );

  if (sources.length === 0) {
    return (
      <p className="text-ax-text-secondary px-1 text-[13px]">{t("chat_activity_no_sources")}</p>
    );
  }

  return (
    <ol className="flex flex-col gap-2">
      {sources.map((source, index) => {
        const number = index + 1;
        const Icon = source.url ? Globe2 : FileText;
        const meta = sourceMeta(source, t);
        const preview = excerptPreview(source);
        const titleClass =
          "focus-visible:outline-ring rounded-ax-inner min-h-6 text-left text-[13px] leading-snug font-medium break-words focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11";
        return (
          <li
            key={source.key}
            ref={rowRef}
            id={sourceAnchorId(messageId, number)}
            tabIndex={-1}
            className="bg-ax-card border-ax-border focus-visible:outline-ring rounded-ax-container focus:bg-ax-selected flex gap-3 border p-3 focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            <span
              aria-hidden="true"
              className="bg-ax-accent-muted text-ax-text-accent rounded-ax-element flex size-8 shrink-0 items-center justify-center text-xs font-bold tabular-nums"
            >
              {number}
            </span>
            <span className="flex min-w-0 flex-1 flex-col gap-1">
              <span className="sr-only">{t("chat_source_number", { number })}</span>
              <span className="flex min-w-0 items-start gap-1.5">
                <Icon aria-hidden="true" className="text-ax-text-secondary mt-px size-4 shrink-0" />
                {source.url ? (
                  <a
                    href={source.url}
                    target="_blank"
                    rel="noreferrer"
                    className={cn(titleClass, "hover:underline")}
                  >
                    {source.title}
                    <ExternalLink aria-hidden="true" className="ms-1 inline size-3 align-[-1px]" />
                    <span className="sr-only"> {t("chat_opens_in_new_tab")}</span>
                  </a>
                ) : source.mcpSnippet || source.infoBlob ? (
                  <button
                    type="button"
                    aria-haspopup="dialog"
                    onClick={(event) => onOpen(source, event.currentTarget)}
                    className={cn(titleClass, "hover:underline")}
                  >
                    {source.title}
                    {source.mcpSnippet?.excerptNumber ? (
                      <span className="sr-only">
                        {" "}
                        {t("chat_source_excerpt", { number: source.mcpSnippet.excerptNumber })}
                      </span>
                    ) : null}
                  </button>
                ) : (
                  <span className="text-[13px] leading-snug font-medium break-words">
                    {source.title}
                  </span>
                )}
              </span>
              {meta && <span className="text-ax-text-secondary ps-[22px] text-xs">{meta}</span>}
              {preview && (
                <span className="text-ax-text-secondary ps-[22px] text-xs leading-relaxed break-words">
                  {preview}
                </span>
              )}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
