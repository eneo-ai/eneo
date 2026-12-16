import { Button } from "@astryxdesign/core/Button";
import {
  ChatMessage as AxChatMessage,
  ChatMessageBubble,
  ChatTokenizedText
} from "@astryxdesign/core/Chat";
import { useAnnounce, useClipboard, useMediaQuery } from "@astryxdesign/core/hooks";
import { IconButton } from "@astryxdesign/core/IconButton";
import { List, ListItem } from "@astryxdesign/core/List";
import { MoreMenu } from "@astryxdesign/core/MoreMenu";
import { Skeleton } from "@astryxdesign/core/Skeleton";
import { Spinner } from "@astryxdesign/core/Spinner";
import { Timestamp } from "@astryxdesign/core/Timestamp";
import { ToggleButton, ToggleButtonGroup } from "@astryxdesign/core/ToggleButton";
import { Check, Copy, ThumbsDown, ThumbsUp } from "lucide-react";
import { useTranslations } from "use-intl";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import {
  CitationSourcesProvider,
  useCitationRemarkPlugins
} from "@/components/ai-elements/citation";
import { ANSWER_TEXT_CLASS, MessageResponse } from "@/components/ai-elements/message";
import { iconUrl } from "@/components/composites/icon-field";
import { EntityAvatar } from "@/components/composites/entity-avatar";
import { useAppContext } from "@/components/providers/app-context";
import { McpAppFrames } from "@/features/mcp-apps/mcp-app-frames";
import { isChartDocumentAsset } from "@/features/mcp-apps/mcp-apps";
import { tableLocationLabel } from "@/features/workspace/preview/table-reference";
import type { PreviewFile } from "@/features/workspace/preview/preview-kind";
import { resolveInrefs, trimPartialInref } from "@/lib/chat/inref";
import type { AnswerRating, EneoUIMessage, KnowledgeOrigin } from "@/lib/chat/types";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";

import { deriveActivity, modelName, type ActivitySource } from "./activity";
import type { ActivityTab } from "./activity-panel";
import type { ChatReferences } from "./chat-references";
import { questionAskedBy } from "./questions";
import type { DocumentDraft } from "./side-panel/document-draft";
import { ActivityPill } from "./activity-pill";
import { ConsultationTrace } from "./consultation-trace";
import { sourceMeta } from "./activity-sources";
import type { TurnDurations } from "./activity-timings";
import {
  answerLinkComponents,
  documentNames,
  DocumentLinksProvider,
  useDocumentNameRemarkPlugins
} from "./answer-links";
import { DocumentLine, DraftLine, type DocumentLineKind } from "./document-line";
import {
  isDocument,
  revisedFileId,
  type ConversationDocument,
  type GeneratedDocument
} from "./side-panel/document-versions";
import {
  messageGeneratedFiles,
  messageToolCalls,
  type ToolCallRecord
} from "./side-panel/message-tool-calls";
import { isTableQuote, parseQuotedQuestion, quotedFileMatches } from "./side-panel/question-quote";
import { useSidePanel, useSidePanelStore } from "./side-panel/use-side-panel";
import {
  assistantClipboardContent,
  canCopyRichText,
  copyRichText,
  getPreferredAssistantCopyFormat,
  type AssistantCopyFormat
} from "./copy-assistant-answer";
import {
  answeringAssistantFromParts,
  InlineImage,
  McpImageStrip,
  mcpReferencesFromParts,
  ToolApprovalCard
} from "./message-parts";
import { approvalForPart } from "./tool-approvals";
import {
  MessageFiles,
  PendingMessageFiles,
  PictureThumbnails,
  type PendingUpload
} from "./message-files";

/** Who answers: the chat partner's name and tile. */
export type AssistantIdentity = { id: string; name: string; iconId?: string | null };

/** An answer's rating and how to change it (null clears it). */
export type AnswerFeedback = {
  value: AnswerRating;
  onChange: (value: AnswerRating) => void;
};

const RATING_VALUE = { good: 1, bad: -1 } as const;

export type ActivityRequest = { tab?: ActivityTab; source?: number };

const NO_KNOWLEDGE: KnowledgeOrigin[] = [];

function messageText(message: EneoUIMessage): string {
  return message.parts
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("\n\n");
}

/**
 * A passage the question quotes from a file or an interactive view. When the
 * file is in the conversation and can be shown, the quote opens it at the passage.
 */
function QuestionQuote({
  quote,
  conversationFiles
}: {
  quote: NonNullable<ReturnType<typeof parseQuotedQuestion>["quote"]>;
  conversationFiles: readonly PreviewFile[];
}) {
  const t = useTranslations();
  const panel = useSidePanel();
  // New quotes carry the exact file identity. Filename matching is only for
  // legacy quotes, and must never substitute a revision for an exact reference.
  const file =
    quote.fileName && panel
      ? conversationFiles.findLast(
          (candidate) => quotedFileMatches(quote, candidate) && panel.canPreview(candidate)
        )
      : undefined;
  const location = tableLocationLabel(quote.locator, (row) => t("table_reference_row", { row }));
  const body = (
    <blockquote className="m-0">
      {isTableQuote(quote.text) ? (
        // Cells quoted from a table carry its header row, and read as a table.
        <div className="text-ax-text-secondary text-sm">
          <MessageResponse>{quote.text}</MessageResponse>
        </div>
      ) : (
        <p className="text-ax-text-secondary m-0 line-clamp-6 text-[13.5px] whitespace-pre-wrap">
          {quote.text}
        </p>
      )}
      {quote.fileName && (
        <footer className="text-ax-text-secondary mt-1 text-xs">
          {quote.fileName}
          {location && <span> · {location}</span>}
        </footer>
      )}
    </blockquote>
  );
  const className =
    "border-ax-border-strong bg-ax-surface rounded-ax-element block w-full border-s-2 px-3 py-2 text-start";
  if (file && panel) {
    return (
      <button
        type="button"
        aria-label={t("file_quote_show", { name: file.name })}
        onClick={(event) => panel.showPassage(file, quote, event.currentTarget)}
        className={cn(
          className,
          "hover:bg-ax-hover focus-visible:outline-ring focus-visible:outline-2 focus-visible:outline-offset-2"
        )}
      >
        {body}
      </button>
    );
  }
  return (
    <div className={className}>
      {body}
      {quote.fileId && (
        <p className="text-ax-text-secondary mt-1 text-xs">{t("table_reference_unavailable")}</p>
      )}
    </div>
  );
}

/**
 * A question as sent: a filled bubble on the right, its files (`children`)
 * below.
 */
function Question({
  text: sent,
  conversationFiles,
  references,
  children
}: {
  text: string;
  conversationFiles: readonly PreviewFile[];
  references?: ChatReferences;
  children?: ReactNode;
}) {
  const t = useTranslations();
  // A question may open with a passage quoted from a file preview.
  const { quote, text } = parseQuotedQuestion(sent);
  return (
    <AxChatMessage
      sender="user"
      name={<span className="sr-only">{t("chat_your_message")}</span>}
      className="w-full"
    >
      {(text || quote) && (
        <ChatMessageBubble className="bg-ax-muted rounded-ax-page flex max-w-[min(100%,32.5rem)] flex-col gap-2 px-[15px] py-2.5 text-[14.5px] leading-normal">
          {quote && <QuestionQuote quote={quote} conversationFiles={conversationFiles} />}
          {/* Pasted text arrives as Markdown; a line break typed in a paragraph stays one.
              A page's references are drawn as pills in the text as it was typed. */}
          {references ? (
            <ChatTokenizedText className="whitespace-pre-wrap" tokens={references.tokens(text)}>
              {text}
            </ChatTokenizedText>
          ) : (
            text && <MessageResponse className="[&_p]:whitespace-pre-wrap">{text}</MessageResponse>
          )}
        </ChatMessageBubble>
      )}
      {children}
    </AxChatMessage>
  );
}

/** The user's question: a filled bubble on the right, attachments as file chips below. */
function UserMessage({
  message,
  conversationFiles,
  references
}: {
  message: EneoUIMessage;
  conversationFiles: readonly PreviewFile[];
  references?: ChatReferences;
}) {
  const files = message.metadata?.files ?? [];
  return (
    <Question
      text={messageText(message)}
      conversationFiles={conversationFiles}
      references={references}
    >
      {files.length > 0 && <MessageFiles files={files} />}
    </Question>
  );
}

/**
 * A question sent but not yet issued: its attachments are still uploading, or
 * it waits for a partner save. It stands in the conversation like any
 * question, mirroring the uploads' progress, until the request is issued and
 * the stored message takes its place. Its files are not controls until then:
 * the stored message replaces them, and a focused one would take the focus with it.
 */
export function PendingQuestion({
  text,
  uploads,
  conversationFiles = NO_FILES,
  references
}: {
  text: string;
  uploads: readonly PendingUpload[];
  conversationFiles?: readonly PreviewFile[];
  references?: ChatReferences;
}) {
  return (
    <Question text={text} conversationFiles={conversationFiles} references={references}>
      <PendingMessageFiles uploads={uploads} />
    </Question>
  );
}

/**
 * What an answer produced, under its text: the pictures it took out of a
 * file as a row of thumbnails, generated images inline, and one line per
 * document that names it and opens it in the side panel. A chart exported
 * only as part of a report is left out. A version a reader saved belongs to
 * the document it revises: it gets no line of its own, and the document's
 * line opens its newest version.
 */
function GeneratedFiles({
  message,
  documents
}: {
  message: EneoUIMessage;
  documents: ConversationDocument[];
}) {
  const calls = messageToolCalls(message);
  const hidden = new Set(
    calls.filter(isChartDocumentAsset).flatMap((call) => call.generatedFileIds)
  );
  const files = messageGeneratedFiles(message).filter(
    (file) => !hidden.has(file.id) && !file.revises_file_id
  );
  if (files.length === 0) return null;
  const latestOf = (file: GeneratedDocument) =>
    documents.find((document) => document.versions.some((version) => version.id === file.id))
      ?.latest ?? file;
  const kindOf = (file: GeneratedDocument): DocumentLineKind => {
    const call = calls.find((candidate) => candidate.generatedFileIds.includes(file.id));
    if (call?.purpose !== "file_creation") return "exported";
    return revisedFileId(call.input) ? "updated" : "created";
  };
  const extractedIds = new Set(
    calls
      .filter((call) => call.purpose === "file_analysis")
      .flatMap((call) => call.generatedFileIds)
  );
  const extracted = files.filter(
    (file) => extractedIds.has(file.id) && file.mimetype?.startsWith("image/")
  );
  const others = files.filter((file) => !extracted.includes(file));
  return (
    <div className="flex flex-col gap-2">
      <PictureThumbnails pictures={extracted} />
      {others.map((file) =>
        // An empty mimetype is the placeholder of an image still being generated.
        !file.mimetype || file.mimetype.startsWith("image/") ? (
          <InlineImage key={file.id} file={file} />
        ) : isDocument(file) ? (
          <DocumentLine key={file.id} file={latestOf(file)} kind={kindOf(file)} />
        ) : null
      )}
    </div>
  );
}

/**
 * "Assistenten tänker…" before any step or text has streamed in. Not a live
 * region: the view announces the finished answer instead (the spinner's own
 * status role is hidden).
 */
/**
 * The badge reads as thinking by default; a question still waiting for its
 * attachments to upload says what it waits for instead.
 */
function ThinkingStatus({ label }: { label?: string }) {
  const t = useTranslations();
  return (
    <span className="bg-ax-accent-muted text-ax-text-accent inline-flex min-h-[30px] items-center gap-1.5 self-start rounded-full ps-2 pe-3 text-[12.5px] font-semibold">
      <span aria-hidden="true" className="flex">
        <Spinner size="md" shade="inherit" />
      </span>
      {label ?? t("chat_assistant_thinking")}
    </span>
  );
}

const SKELETON_LINES = ["100%", "88%", "56%"];

/** Placeholder lines where the answer will stream in (decorative). */
function AnswerSkeleton() {
  return (
    <div aria-hidden="true" className="flex w-full flex-col gap-[9px] pt-0.5">
      {SKELETON_LINES.map((width, index) => (
        <Skeleton key={width} index={index} width={width} height={11} radius={1} />
      ))}
    </div>
  );
}

/** Header row of an answer: tile, assistant name (the message's accessible name) and model. */
function AssistantName({
  assistant,
  model,
  handle
}: {
  assistant: AssistantIdentity;
  model: string | null;
  handle: string | null;
}) {
  const t = useTranslations();
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
      <EntityAvatar
        id={assistant.id}
        name={assistant.name}
        src={iconUrl(assistant.iconId)}
        size="sm"
      />
      <span className="text-ax-text text-[13.5px] leading-snug font-semibold">
        <span className="sr-only">{t("chat_answer_from")} </span>
        {assistant.name}
      </span>
      {handle && (
        <span className="bg-ax-muted text-ax-text-secondary rounded-full px-2 py-0.5 text-xs font-medium">
          @{handle}
        </span>
      )}
      {model && (
        <span className="text-ax-text-secondary text-[12.5px] leading-snug font-normal">
          {model}
        </span>
      )}
    </span>
  );
}

function AnswerActions({
  text,
  hasActivity,
  onShowActivity,
  onDebug,
  feedback,
  timestamp
}: {
  text: string;
  hasActivity: boolean;
  onShowActivity: (trigger: HTMLElement) => void;
  /** Opens the answer's Felsök tab (users with `assistant_debug`). */
  onDebug: ((trigger: HTMLElement) => void) | null;
  feedback: AnswerFeedback | null;
  timestamp: string | null;
}) {
  const t = useTranslations();
  const { settings } = useAppContext();
  const preferred = getPreferredAssistantCopyFormat(settings);
  const moreRef = useRef<HTMLDivElement>(null);
  const { copy: copyText } = useClipboard();

  // Confirmed at the button (a check and "Kopierad!" for two seconds, and said
  // aloud), not with a toast: a toast rests over the docked composer on a
  // phone. A rich-text copy does not go through useClipboard, so the state is
  // kept here for both formats. A refusal is still a toast, to be read.
  const announce = useAnnounce();
  const [copiedNow, setCopiedNow] = useState(false);
  useEffect(() => {
    if (!copiedNow) return;
    const id = setTimeout(() => setCopiedNow(false), 2000);
    return () => clearTimeout(id);
  }, [copiedNow]);
  const copy = useCallback(
    async (format: AssistantCopyFormat) => {
      let copied = false;
      try {
        const { text: plainText, html } = assistantClipboardContent(text, format);
        copied =
          html !== null && canCopyRichText()
            ? await copyRichText({ text: plainText, html })
            : await copyText(typeof plainText === "string" ? plainText : await plainText);
      } catch {
        // A failed renderer import uses the same refusal feedback as a denied write.
      }
      if (copied) {
        setCopiedNow(true);
        announce(t("copied"));
      } else toast.error(t("copy_failed"));
    },
    [announce, copyText, t, text]
  );

  // Decision 7: on touch the actions say what they do ("Kopiera", "Bra
  // svar", "Dåligt svar"), 44 px targets 8 px apart; a mouse keeps the icons
  // with tooltips. Known once hydrated; answers render after that.
  const labelled = useMediaQuery("(pointer: coarse)");
  const iconClass = "pointer-coarse:size-11";
  // The panel returns focus to the menu button that opened it.
  const openPanel = (open: (trigger: HTMLElement) => void) => {
    const trigger = moreRef.current?.querySelector("button");
    if (trigger) open(trigger);
  };
  const moreItems = [
    { label: t("copy_as_richtext"), onClick: () => void copy("richtext") },
    { label: t("copy_as_markdown"), onClick: () => void copy("markdown") },
    ...(hasActivity
      ? [{ label: t("chat_show_activity"), onClick: () => openPanel(onShowActivity) }]
      : []),
    ...(onDebug ? [{ label: t("chat_debug_action"), onClick: () => openPanel(onDebug) }] : [])
  ];

  return (
    <div
      className={cn(
        "text-ax-text-secondary -ms-1.5 flex w-full items-center",
        // On a phone the label starts on the answer's left edge, its button in the gutter.
        labelled
          ? "phone:-ms-2.75 flex-wrap gap-2 [&_.astryx-toggle-button-group]:gap-2"
          : "gap-0.5"
      )}
    >
      {labelled ? (
        // Shown "Kopiera", named "Kopiera svaret": the name starts with what it shows.
        <Button
          variant="ghost"
          size="sm"
          label={t("chat_copy_answer")}
          onClick={() => void copy(preferred)}
        >
          {copiedNow ? t("copied") : t("copy")}
        </Button>
      ) : (
        <IconButton
          label={t("chat_copy_answer")}
          tooltip={preferred === "richtext" ? t("copy_as_richtext") : t("copy_as_markdown")}
          icon={copiedNow ? <Check className="size-4" /> : <Copy className="size-4" />}
          variant="ghost"
          size="sm"
          className={iconClass}
          onClick={() => void copy(preferred)}
        />
      )}
      {feedback && (
        // ToggleButton takes no className: size its buttons for touch from here.
        <span className="contents pointer-coarse:[&_button]:min-h-11 pointer-coarse:[&_button]:min-w-11">
          {/* One choice at a time; pressing the chosen one again clears it.
              With icons, a filled thumb marks the choice besides the pressed
              background. */}
          <ToggleButtonGroup
            label={t("feedback_group_label")}
            size="sm"
            value={feedback.value === 1 ? "good" : feedback.value === -1 ? "bad" : null}
            onChange={(next) =>
              feedback.onChange(next === "good" || next === "bad" ? RATING_VALUE[next] : null)
            }
          >
            <ToggleButton
              value="good"
              label={t("chat_feedback_good")}
              isIconOnly={!labelled}
              icon={labelled ? undefined : <ThumbsUp className="size-4" />}
              pressedIcon={
                labelled ? undefined : <ThumbsUp className="size-4" fill="currentColor" />
              }
            />
            <ToggleButton
              value="bad"
              label={t("chat_feedback_bad")}
              isIconOnly={!labelled}
              icon={labelled ? undefined : <ThumbsDown className="size-4" />}
              pressedIcon={
                labelled ? undefined : <ThumbsDown className="size-4" fill="currentColor" />
              }
            />
          </ToggleButtonGroup>
        </span>
      )}
      <div ref={moreRef} className="contents">
        {/* No className: MoreMenu puts it on the menu, not on its button (the
            theme already makes the button 44 px on touch). Centred, the menu
            slides along the row to fit its longest label: start-aligned, a
            button near the right edge (the labelled row on a phone) left it
            only the space to its right. */}
        <MoreMenu
          label={t("chat_more_actions")}
          items={moreItems}
          size="sm"
          placement="below"
          alignment="center"
        />
      </div>
      <span className="flex-1" />
      {timestamp && (
        <span className={labelled ? "phone:ps-2.75" : undefined}>
          <Timestamp value={timestamp} format="date_time" />
        </span>
      )}
    </div>
  );
}

/** Sources shown under an answer before "Visa alla N källor". */
const SOURCES_SHOWN = 5;

/**
 * The answer's sources as a numbered list under it (decision 6), so what it
 * rests on is seen without opening anything. A row opens that source in the
 * Aktivitet panel or sheet, as its citation in the text does, and is named
 * the same ("Källa 2: …").
 */
function AnswerSources({
  messageId,
  sources,
  onOpen
}: {
  messageId: string;
  sources: ActivitySource[];
  onOpen: (index: number, trigger: HTMLElement) => void;
}) {
  const t = useTranslations();
  const shown = sources.slice(0, SOURCES_SHOWN);
  return (
    <div className="border-ax-border flex flex-col gap-1 border-t pt-2">
      <List
        density="balanced"
        edge="outset"
        header={
          <span className="text-ax-text-secondary text-[13px] font-semibold">
            {t("chat_sources_label")}
          </span>
        }
      >
        {shown.map((source, index) => (
          <ListItem
            key={`${messageId}-${source.key}`}
            label={
              <>
                <span className="sr-only">{t("chat_source_number", { number: index + 1 })} </span>
                {source.title}
              </>
            }
            description={sourceMeta(source, t) || undefined}
            onClick={(event) => onOpen(index, event.currentTarget as HTMLElement)}
            startContent={
              <span
                aria-hidden="true"
                className="bg-ax-accent-muted text-ax-text-accent rounded-ax-inner flex size-6 shrink-0 items-center justify-center text-xs font-semibold tabular-nums"
              >
                {index + 1}
              </span>
            }
          />
        ))}
      </List>
      {sources.length > SOURCES_SHOWN && (
        <Button
          variant="ghost"
          size="sm"
          label={t("chat_show_all_sources", { count: sources.length })}
          onClick={(event) => onOpen(SOURCES_SHOWN, event.currentTarget as HTMLElement)}
          className="self-start"
        />
      )}
    </div>
  );
}

const NO_DOCUMENTS: ConversationDocument[] = [];

function AssistantMessage({
  message,
  assistant,
  isStreaming,
  showResponseLabel,
  liveAnswering,
  knowledge,
  durations,
  activityExpanded,
  onActivityToggle,
  feedback,
  canDebug,
  sessionId,
  documents,
  draft,
  references,
  previousMessage,
  toolCards,
  showQuestion
}: {
  message: EneoUIMessage;
  assistant: AssistantIdentity;
  isStreaming: boolean;
  showResponseLabel: boolean | undefined;
  liveAnswering: { id: string; handle: string } | null;
  knowledge: KnowledgeOrigin[];
  durations: TurnDurations | null;
  activityExpanded: boolean;
  onActivityToggle?: (trigger: HTMLElement, request?: ActivityRequest) => void;
  feedback: AnswerFeedback | null;
  canDebug: boolean;
  sessionId: string | null;
  documents: ConversationDocument[];
  draft: DocumentDraft | null;
  references?: ChatReferences;
  previousMessage?: EneoUIMessage;
  toolCards?: ToolCards;
  showQuestion: boolean;
}) {
  const question = showQuestion ? questionAskedBy(message)?.question : null;
  // Only a document link's click reads the panel; its document lines follow it themselves.
  const panel = useSidePanelStore();
  const text = messageText(message);
  // The names an answer can mention a document by: each is a link to it.
  const names = useMemo(
    () => documentNames(documents.flatMap((document) => document.versions)),
    [documents]
  );
  const documentPlugins = useDocumentNameRemarkPlugins(names);
  const documentLinks = useMemo(
    () => ({
      names,
      fileFor: (name: string) => {
        // The file meant: the one this answer created, else the newest document of that name.
        const own = messageGeneratedFiles(message).findLast(
          (candidate) => isDocument(candidate) && nameMatches(candidate, name)
        );
        return (
          own ??
          documents.findLast((document) =>
            document.versions.some((version) => nameMatches(version, name))
          )?.latest
        );
      },
      onOpen: (file: GeneratedDocument, trigger: HTMLElement) => panel?.open(file, trigger)
    }),
    [names, documents, message, panel]
  );
  const answering =
    message.metadata?.answeringAssistant ??
    answeringAssistantFromParts(message.parts) ??
    (isStreaming ? liveAnswering : null);
  // A group chat names the member that answered by its own setting; an
  // assistant names another assistant (a specialist) that wrote the answer.
  const labelled = showResponseLabel ?? (!!answering && answering.id !== assistant.id);
  const mcpReferences = mcpReferencesFromParts(message.parts, message.metadata?.mcpToolReferences);
  const activity = useMemo(
    () =>
      deriveActivity(message, {
        streaming: isStreaming,
        knowledge,
        tokens: durations?.tokens ?? null
      }),
    [message, isStreaming, knowledge, durations?.tokens]
  );
  const sources = activity.sources;
  const sourceIds = sources.map((source) => source.sourceId);
  const citationPlugins = useCitationRemarkPlugins(sources.length, message.id);
  const referencePlugins = references?.remarkPlugins;
  const remarkPlugins = useMemo(
    () => [...citationPlugins, ...documentPlugins, ...(referencePlugins ?? [])],
    [citationPlugins, documentPlugins, referencePlugins]
  );
  const openSource = useCallback(
    (index: number, trigger: HTMLElement) =>
      onActivityToggle?.(trigger, { tab: "sources", source: index }),
    [onActivityToggle]
  );
  const textParts = message.parts.filter((part) => part.type === "text");
  const hasText = text.trim().length > 0;
  const awaitingText =
    isStreaming &&
    !hasText &&
    !message.parts.some((part) => approvalForPart(part)?.status === "pending");

  return (
    <AxChatMessage
      sender="assistant"
      name={
        <AssistantName
          assistant={assistant}
          model={modelName(message)}
          handle={labelled && answering ? answering.handle : null}
        />
      }
      className="w-full"
    >
      <div className="flex w-full min-w-0 flex-col gap-3 pt-1">
        {activity.hasActivity && (
          <ActivityPill
            activity={activity}
            durations={durations}
            expanded={activityExpanded}
            onToggle={(trigger) => onActivityToggle?.(trigger)}
          />
        )}
        {awaitingText && !activity.hasActivity && <ThinkingStatus />}
        {awaitingText && <AnswerSkeleton />}
        {message.parts.map((part, index) => {
          if (part.type === "text") {
            if (!part.text.trim()) return null;
            const last = part === textParts.at(-1);
            const streamingThis = isStreaming && last;
            const preview =
              last &&
              !isStreaming &&
              part.state !== "streaming" &&
              !message.parts.some((item) => item.type === "data-error")
                ? references?.answerPreview?.(part.text, message, previousMessage)
                : null;
            const body = preview?.before ?? part.text;
            return (
              <CitationSourcesProvider
                key={index}
                value={sources}
                prefix={message.id}
                onOpenSource={openSource}
              >
                <DocumentLinksProvider value={documentLinks}>
                  {body.trim() && (
                    <MessageResponse
                      className={ANSWER_TEXT_CLASS}
                      remarkPlugins={remarkPlugins}
                      components={references?.components ?? answerLinkComponents}
                      isAnimating={streamingThis}
                    >
                      {resolveInrefs(streamingThis ? trimPartialInref(body) : body, sourceIds)}
                    </MessageResponse>
                  )}
                  {preview?.content}
                </DocumentLinksProvider>
              </CitationSourcesProvider>
            );
          }
          if (part.type === "data-consultation" && !isStreaming) return null;
          const approval = approvalForPart(part);
          if (approval) {
            return <ToolApprovalCard key={approval.approval_id} data={approval} />;
          }
          return null;
        })}
        {toolCards
          ? messageToolCalls(message).map((call) => (
              <Fragment key={call.toolCallId}>{toolCards(call)}</Fragment>
            ))
          : null}
        {question && (
          <p className="text-ax-text m-0 text-sm font-medium">
            {references?.plainText?.(question) ?? question}
          </p>
        )}
        <McpImageStrip references={mcpReferences} />
        <ConsultationTrace
          parts={message.parts}
          streaming={isStreaming}
          sessionId={sessionId ?? null}
        />
        <McpAppFrames message={message} live={isStreaming} sessionId={sessionId} />
        {draft && <DraftLine draft={draft} />}
        <GeneratedFiles message={message} documents={documents} />
        {hasText && !isStreaming && sources.length > 0 && onActivityToggle && (
          <AnswerSources messageId={message.id} sources={sources} onOpen={openSource} />
        )}
        {hasText && !isStreaming && (
          <AnswerActions
            text={text}
            // The panel is also where the reader sees what the model was told
            // about the present, so an answer with no steps can still open it.
            hasActivity={activity.hasActivity || activity.context !== null}
            onShowActivity={(trigger) => onActivityToggle?.(trigger, { tab: "steps" })}
            onDebug={
              canDebug && onActivityToggle
                ? (trigger) => onActivityToggle(trigger, { tab: "debug" })
                : null
            }
            feedback={feedback}
            timestamp={message.metadata?.createdAt ?? durations?.finishedAt ?? null}
          />
        )}
      </div>
    </AxChatMessage>
  );
}

/**
 * One conversation message. User questions are right-aligned bubbles; answers
 * carry a header (tile, assistant, model), the activity pill that opens the
 * Aktivitet panel, the answer as prose with inline citations, tool
 * approvals, files and an actions row. Shared by ChatView and the design mock
 * page so the two never drift: ChatView owns data and streaming, this owns the
 * presentation.
 */
export function ChatMessage({
  message,
  assistant,
  isStreaming = false,
  showResponseLabel,
  liveAnswering = null,
  knowledge = NO_KNOWLEDGE,
  durations = null,
  activityExpanded = false,
  onActivityToggle,
  feedback = null,
  canDebug = false,
  sessionId = null,
  conversationFiles = NO_FILES,
  documents = NO_DOCUMENTS,
  draft = null,
  references,
  previousMessage,
  toolCards,
  showQuestion = false
}: {
  message: EneoUIMessage;
  assistant: AssistantIdentity;
  isStreaming?: boolean;
  /**
   * Group chats: whether an answer names the member that wrote it. Unset for
   * an assistant, whose answer names a specialist that wrote it.
   */
  showResponseLabel?: boolean;
  liveAnswering?: { id: string; handle: string } | null;
  knowledge?: KnowledgeOrigin[];
  durations?: TurnDurations | null;
  activityExpanded?: boolean;
  onActivityToggle?: (trigger: HTMLElement, request?: ActivityRequest) => void;
  /** A finished answer of a saved conversation: its rating control. */
  feedback?: AnswerFeedback | null;
  /** The viewer may debug assistants and the answer is saved: a "Felsök" action. */
  canDebug?: boolean;
  /** The saved conversation, for the results an interactive view reads. */
  sessionId?: string | null;
  /** Every file of the conversation, so a quoted passage can open its file. */
  conversationFiles?: readonly PreviewFile[];
  /** The documents the assistant made in the conversation, so an answer can name them. */
  documents?: ConversationDocument[];
  /** The document this answer is writing now, which the answer offers to show. */
  draft?: DocumentDraft | null;
  /** What the conversation can refer to: pills in questions and answers. */
  references?: ChatReferences;
  previousMessage?: EneoUIMessage;
  /** A page's own card for a tool call of an answer (the flow chat's run card), drawn after the answer. */
  toolCards?: ToolCards;
  /** A past question belongs to its assistant turn, regardless of what came next. */
  showQuestion?: boolean;
}) {
  if (message.role === "user") {
    return (
      <UserMessage
        message={message}
        conversationFiles={conversationFiles}
        references={references}
      />
    );
  }
  return (
    <AssistantMessage
      message={message}
      assistant={assistant}
      isStreaming={isStreaming}
      showResponseLabel={showResponseLabel}
      liveAnswering={liveAnswering}
      knowledge={knowledge}
      durations={durations}
      activityExpanded={activityExpanded}
      onActivityToggle={onActivityToggle}
      feedback={feedback}
      canDebug={canDebug}
      sessionId={sessionId}
      documents={documents}
      draft={draft}
      references={references}
      previousMessage={previousMessage}
      toolCards={toolCards}
      showQuestion={showQuestion}
    />
  );
}

/**
 * What a page draws for one tool call of an answer, or null for a call it
 * has nothing to show for: the flow chat's run card for a started run.
 */
export type ToolCards = (call: ToolCallRecord) => ReactNode;

const NO_FILES: PreviewFile[] = [];

/** Whether a document goes by `name`: its file name, or its title for a Markdown document. */
function nameMatches(file: { name: string }, name: string): boolean {
  return file.name === name || file.name.replace(/\.(md|markdown)$/i, "") === name;
}

/**
 * Placeholder answer while the question is sent and nothing has streamed
 * yet: the header, a "thinking" status and skeleton lines (aria-hidden; the
 * live region announces the finished answer instead).
 */
export function PendingAnswer({
  assistant,
  status
}: {
  assistant: AssistantIdentity;
  /** What is waited for, when it is not the model: the question's uploads. */
  status?: string;
}) {
  return (
    <AxChatMessage
      sender="assistant"
      name={<AssistantName assistant={assistant} model={null} handle={null} />}
      className="w-full"
    >
      <div className="flex w-full flex-col gap-3 pt-1">
        <ThinkingStatus label={status} />
        <AnswerSkeleton />
      </div>
    </AxChatMessage>
  );
}
