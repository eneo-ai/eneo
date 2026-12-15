import { Button } from "@astryxdesign/core/Button";
import {
  ChatComposer,
  ChatComposerDrawer,
  useChatComposerContext,
  type ChatComposerInputHandle,
  type ChatComposerTrigger
} from "@astryxdesign/core/Chat";
import { useAnnounce, useMediaQuery, useMergedRefs } from "@astryxdesign/core/hooks";
import { Popover } from "@astryxdesign/core/Popover";
import { isImeKeyEvent } from "@astryxdesign/core/utils";
import {
  ArrowUp,
  BookOpen,
  ChevronDown,
  CircleAlert,
  Folder,
  Globe,
  Paperclip,
  Square,
  TextQuote,
  TriangleAlert,
  X
} from "lucide-react";
import { clipboardHasFormattedText, clipboardMarkdown } from "@eneo/rich-paste";
import { useTranslations } from "use-intl";
import {
  useEffect,
  useId,
  useImperativeHandle,
  useRef,
  useState,
  type ClipboardEvent,
  type KeyboardEvent,
  type ReactNode,
  type Ref
} from "react";
import { useFileDrop } from "@/features/files/use-file-drop";
import { revealProblems } from "@/components/composites/field-problem";
import { ChatComposerInput } from "@/components/astryx/chat-composer-input";
import type { ComposerInsert } from "./chat-references";
import type { ChatPartner, KnowledgeOrigin } from "@/lib/chat/types";
import { cn } from "@/lib/utils";
import { ComposerAttachments } from "./attachments";
import { tableQuoteSummary } from "./side-panel/question-quote";
import type { useAttachments } from "./use-attachments";

type Attachments = ReturnType<typeof useAttachments>;

/** Shared look of the composer's pill buttons (attach, knowledge). */
const PILL_CLASS =
  "focus-visible:outline-ring inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full px-2.5 text-[13px] font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 disabled:cursor-not-allowed disabled:text-ax-text-disabled pointer-coarse:h-11 pointer-coarse:min-w-11";
const PILL_ACTIVE_CLASS = "bg-ax-accent-muted text-ax-text-accent";

/**
 * What a page holds of the composer's text field: a way to focus it, and the
 * element itself for focus rescue, for both the textarea and reference input.
 */
export type ComposerHandle = ComposerInsert & {
  focus: () => void;
  element: HTMLElement | null;
};

// After all parts of an appended request (including token portals) have
// rendered, reveal the new caret without moving the surrounding conversation.
function revealEnd(field: HTMLElement) {
  requestAnimationFrame(() => {
    if (document.activeElement !== field || field.scrollHeight <= field.clientHeight) return;
    // A keyboard scroll already in flight can finish after this jump.
    // Correct it once, giving the user's next input unconditional priority.
    const pending = new AbortController();
    const stop = () => pending.abort();
    const options = { signal: pending.signal };
    for (const event of ["blur", "keydown", "input", "pointerdown", "wheel"]) {
      field.addEventListener(event, stop, options);
    }
    field.addEventListener(
      "scrollend",
      () => {
        if (field.scrollTop + field.clientHeight >= field.scrollHeight - 1) return;
        stop();
        field.scrollTop = field.scrollHeight;
      },
      options
    );
    field.scrollTop = field.scrollHeight;
  });
}

// Keep the edit in the browser's undo history in both types of field.
function insertAtSelection(command: "insertText" | "insertLineBreak", text?: string) {
  // eslint-disable-next-line @typescript-eslint/no-deprecated -- no replacement keeps undo
  return document.execCommand?.(command, false, text);
}

/**
 * The composer's text field. A real <textarea> (e2e and assistive tech rely
 * on it) wired to Astryx ChatComposer's context. Where there is a keyboard
 * (`returnSends`) Return sends and Shift+Return adds a line, as in other
 * chats; on a touch screen Return adds a line, as in any text field. ⌘ or
 * Ctrl+Return sends everywhere; the hint is in its description. Return that
 * commits an input method's word never sends, pasted files become attachments,
 * pasted formatted text becomes Markdown and Backspace in an empty field
 * removes the last attachment.
 */
function ComposerTextarea({
  label,
  describedBy,
  invalid,
  waiting,
  placeholder,
  onSend,
  onPasteFiles,
  onBackspaceEmpty,
  rows,
  returnSends,
  ref
}: {
  label: string;
  describedBy: string;
  invalid: boolean;
  waiting: boolean;
  placeholder: string;
  onSend: () => void;
  onPasteFiles: (files: File[]) => void;
  onBackspaceEmpty: () => void;
  rows: number;
  returnSends: boolean;
  ref?: Ref<ComposerHandle>;
}) {
  const composer = useChatComposerContext();
  const field = useRef<HTMLTextAreaElement>(null);
  const onChange = useRef(composer?.onChange);
  useEffect(() => {
    onChange.current = composer?.onChange;
  });
  useImperativeHandle(ref, () => {
    const insertText = (text: string) => {
      const element = field.current;
      if (!element) return;
      element.focus();
      element.setRangeText(text, element.selectionStart, element.selectionEnd, "end");
      onChange.current?.(element.value);
    };
    return {
      focus: () => field.current?.focus(),
      get element() {
        return field.current;
      },
      startLineAtEnd: () => {
        const element = field.current;
        if (!element) return;
        const end = element.value.length;
        element.setSelectionRange(end, end);
        element.focus();
        if (end && !element.value.endsWith("\n")) insertText("\n");
        revealEnd(element);
      },
      insertText,
      insertToken: (token) => insertText(token.value)
    };
  }, []);
  const [composing, setComposing] = useState(false);
  // Shift held at the paste is the browser's "paste as plain text" shortcut;
  // Shift+Insert is an ordinary paste.
  const plainPaste = useRef(false);

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    plainPaste.current = event.shiftKey && event.key !== "Insert";
    if (
      event.key === "Enter" &&
      (event.metaKey || event.ctrlKey || (returnSends && !event.shiftKey))
    ) {
      // keyCode 229: Safari's Return that commits a word, after compositionend.
      if (composing || isImeKeyEvent(event.nativeEvent)) return;
      event.preventDefault();
      // Focus can arrive here while Return is still held on an answer card.
      if (!event.repeat) onSend();
      return;
    }
    if (event.key === "Backspace" && event.currentTarget.value === "") {
      onBackspaceEmpty();
    }
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if (waiting) return;
    const files: File[] = [];
    for (const item of event.clipboardData?.items ?? []) {
      if (item.kind === "file") {
        const file = item.getAsFile();
        if (file) files.push(file);
      }
    }
    // A word processor adds a picture of the copied text; the text is the paste.
    if (files.length > 0 && !clipboardHasFormattedText(event.clipboardData)) {
      event.preventDefault();
      onPasteFiles(files);
      return;
    }
    const markdown = plainPaste.current ? null : clipboardMarkdown(event.clipboardData);
    if (markdown === null) return;
    event.preventDefault();
    const field = event.currentTarget;
    if (!insertAtSelection("insertText", markdown)) {
      field.setRangeText(markdown, field.selectionStart, field.selectionEnd, "end");
      composer?.onChange(field.value);
    }
  };

  return (
    <textarea
      ref={field}
      name="message"
      readOnly={waiting}
      rows={rows}
      value={composer?.value ?? ""}
      onChange={(event) => composer?.onChange(event.currentTarget.value)}
      onKeyDown={onKeyDown}
      onKeyUp={(event) => {
        plainPaste.current = event.shiftKey;
      }}
      onPaste={onPaste}
      onCompositionStart={() => setComposing(true)}
      onCompositionEnd={() => setComposing(false)}
      aria-label={label}
      aria-describedby={describedBy}
      aria-invalid={invalid || undefined}
      placeholder={placeholder}
      // The Astryx ChatComposer around this textarea draws the 3:1 focus ring
      // (focus-within), so the field itself has none.
      // eslint-disable-next-line eneo/no-weak-focus-indicator -- ring drawn by ChatComposer
      className="text-ax-text placeholder:text-ax-text-secondary block [field-sizing:content] max-h-[min(12rem,30dvh)] min-h-[46px] w-full resize-none bg-transparent px-1.5 py-0.5 text-base leading-normal focus:outline-none"
    />
  );
}

// Shift+Enter at the end leaves an extra newline node for the caret.
// Replace only that placeholder, as typing would. Editing can also leave
// empty text nodes after it. Keep every existing token and its portal.
function selectDraftEnd(editable: HTMLElement, value: string) {
  const selection = window.getSelection();
  let last = editable.lastChild;
  while (last instanceof Text && !last.length) last = last.previousSibling;
  if (last instanceof Text && last.data === "\n" && value.endsWith("\n\n")) {
    selection?.setBaseAndExtent(last, 0, last, 1);
  } else {
    selection?.collapse(editable, editable.childNodes.length);
  }
}

const isToken = (node: Node | null): node is HTMLElement =>
  node instanceof HTMLElement && node.hasAttribute("data-astryx-token");
const isBlank = (node: Node | null): node is Text =>
  node?.nodeType === Node.TEXT_NODE && /^[  ]?$/.test(node.textContent ?? "");

/**
 * Removes the token (a pill) just before a collapsed caret, with the blank
 * Astryx keeps after it. One Backspace takes the pill; Astryx's own handling
 * only takes the blank first, which looks like nothing happened. False when
 * the caret is not right after a token.
 */
function removeTokenBeforeCaret(editable: HTMLElement): boolean {
  const selection = window.getSelection();
  if (!selection?.rangeCount || !selection.isCollapsed) return false;
  const { startContainer: node, startOffset: offset } = selection.getRangeAt(0);
  if (!editable.contains(node)) return false;
  let before: Node | null;
  if (node.nodeType === Node.TEXT_NODE) {
    // At the start of a text, or at the end of the blank after a token.
    if (offset === 0) before = node.previousSibling;
    else if (isBlank(node) && offset === (node.textContent?.length ?? 0)) before = node;
    else return false;
  } else if (node === editable) {
    before = editable.childNodes[offset - 1] ?? null;
  } else {
    return false;
  }
  const blank = isBlank(before) ? before : null;
  const token = blank ? blank.previousSibling : before;
  if (!isToken(token)) return false;
  blank?.remove();
  token.remove();
  return true;
}

/**
 * The composer's text field: Astryx ChatComposerInput on ChatComposer's
 * context. Return keys as in ComposerTextarea (`returnSends`); an IME's
 * Return commits its candidate instead. Pasted or
 * dropped files become attachments and Backspace in an empty field removes
 * the last attachment. Message history and paste-as-token are off: a chat
 * draft is the person's own text. With `triggers`, typing their character
 * opens a menu whose picks become inline tokens (the flow chat's references).
 */
function ComposerInput({
  label,
  describedBy,
  invalid,
  waiting,
  placeholder,
  onSend,
  onPasteFiles,
  onBackspaceEmpty,
  minRows,
  triggers,
  returnSends,
  ref
}: {
  label: string;
  describedBy: string;
  invalid: boolean;
  waiting: boolean;
  placeholder: string;
  onSend: () => void;
  onPasteFiles: (files: File[]) => void;
  onBackspaceEmpty: () => void;
  minRows: 1 | 2;
  triggers?: ChatComposerTrigger[];
  returnSends: boolean;
  ref?: Ref<ComposerHandle>;
}) {
  const handle = useRef<ChatComposerInputHandle>(null);
  const root = useRef<HTMLDivElement>(null);
  const composing = useRef(false);
  useImperativeHandle(
    ref,
    () => ({
      focus: () => handle.current?.focus(),
      get element() {
        return root.current?.querySelector<HTMLElement>("[contenteditable]") ?? null;
      },
      startLineAtEnd: () => {
        const editable = root.current?.querySelector<HTMLElement>("[contenteditable]");
        const input = handle.current;
        if (!editable || !input) return;
        const value = input.getValue();
        selectDraftEnd(editable, value);
        input.focus();
        if (value && !value.endsWith("\n")) input.insertText("\n");
        revealEnd(editable);
      },
      insertToken: (token) => {
        handle.current?.focus();
        handle.current?.insertToken(token);
        // Astryx's menu emits the change after its own insert; the public
        // insert does not, so the field would keep its placeholder and the
        // page its old value.
        root.current
          ?.querySelector("[contenteditable]")
          ?.dispatchEvent(new Event("input", { bubbles: true }));
      },
      insertText: (text) => {
        const editable = root.current?.querySelector<HTMLElement>("[contenteditable]");
        handle.current?.focus();
        handle.current?.insertText(text);
        if (!editable) return;
        // Astryx reads the text before the caret from the text node the
        // caret is in; a programmatic insert can leave the caret between
        // nodes instead. Put it at the end of the text just written.
        const selection = window.getSelection();
        const range = selection?.rangeCount ? selection.getRangeAt(0) : null;
        if (selection && range?.collapsed && range.startContainer === editable) {
          const node = editable.childNodes[range.startOffset - 1];
          if (node?.nodeType === Node.TEXT_NODE) {
            const caret = document.createRange();
            caret.setStart(node, node.textContent?.length ?? 0);
            caret.collapse(true);
            selection.removeAllRanges();
            selection.addRange(caret);
          }
        }
        // Astryx opens a trigger menu from the input event, not from the insert.
        editable.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }),
    []
  );

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    // An open trigger menu has taken its keys before this runs.
    if (event.key === "Enter") {
      // Astryx leaves an IME's Enter alone (keyCode 229 too: Safari's Return
      // that commits a word, after compositionend); so does this.
      if (isImeKeyEvent(event.nativeEvent)) return;
      if (composing.current) {
        // Astryx submits when the browser omits isComposing on the final key.
        event.preventDefault();
        return;
      }
      // Sending is the page's: a blocked send keeps the text (Astryx's own
      // Enter would clear the field first).
      event.preventDefault();
      if (event.metaKey || event.ctrlKey || (returnSends && !event.shiftKey)) {
        if (!event.repeat) onSend();
      } else if (!insertAtSelection("insertLineBreak")) {
        // Prefer the browser's line break: typing after an isolated newline
        // text node from Astryx can put the next word on the previous line.
        handle.current?.insertText("\n");
        root.current
          ?.querySelector("[contenteditable]")
          ?.dispatchEvent(new Event("input", { bubbles: true }));
      }
      return;
    }
    if (event.key === "Backspace") {
      const editable = root.current?.querySelector<HTMLElement>("[contenteditable]");
      if (editable && removeTokenBeforeCaret(editable)) {
        event.preventDefault();
        // Astryx emits the change and drops the token's portal on input.
        editable.dispatchEvent(new Event("input", { bubbles: true }));
        return;
      }
      if ((handle.current?.getValue() ?? "") === "") onBackspaceEmpty();
    }
  };

  return (
    <ChatComposerInput
      ref={root}
      handleRef={handle}
      isDisabled={waiting}
      label={label}
      aria-describedby={describedBy}
      aria-invalid={invalid || undefined}
      placeholder={placeholder}
      hasHistory={false}
      pasteAsToken={false}
      onFiles={onPasteFiles}
      onKeyDown={onKeyDown}
      onCompositionStart={() => {
        composing.current = true;
      }}
      onCompositionEnd={() => {
        composing.current = false;
      }}
      triggers={triggers}
      className={cn(
        "py-0.5",
        // An empty token field can collapse after closing a fullscreen
        // dialog. Reserve the line even while the placeholder is visible.
        minRows === 2
          ? "[&_[contenteditable=true]]:min-h-[2.75rem]"
          : "[&_[contenteditable=true]]:min-h-[1.5rem]"
      )}
    />
  );
}

/**
 * "Kunskap: <källa>" pill for partners with knowledge attached. Knowledge is
 * read-only per conversation: the popover explains the configured search
 * timing and lists the collections and websites the assistant can use.
 */
function KnowledgePill({
  knowledge,
  mode
}: {
  knowledge: KnowledgeOrigin[];
  mode?: ChatPartner["knowledgeMode"];
}) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const first = knowledge[0];
  if (!first) return null;
  const more = knowledge.length - 1;
  return (
    <Popover
      isOpen={open}
      onOpenChange={setOpen}
      placement="above"
      label={t("chat_knowledge_popover_label")}
      closeButtonLabel={t("close")}
      width={288}
      content={
        <div className="flex flex-col gap-2 p-1">
          <p className="text-ax-text-secondary text-xs">
            {t(
              mode === "inject"
                ? "knowledge_mode_inject_hint"
                : mode === "tool"
                  ? "knowledge_mode_tool_hint"
                  : "chat_knowledge_popover_hint"
            )}
          </p>
          <ul className="flex flex-col gap-1">
            {knowledge.map((origin) => {
              const Icon = origin.kind === "website" ? Globe : Folder;
              return (
                <li key={origin.id} className="flex min-w-0 items-center gap-2 text-[13px]">
                  <Icon aria-hidden="true" className="text-ax-text-secondary size-3.5 shrink-0" />
                  <span className="truncate pointer-coarse:break-words pointer-coarse:whitespace-normal">
                    {origin.name}
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
      }
    >
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        className={cn(PILL_CLASS, PILL_ACTIVE_CLASS, "max-w-[14rem]")}
      >
        <BookOpen aria-hidden="true" className="size-[15px] shrink-0" />
        <span className="truncate max-sm:sr-only">
          {t("chat_knowledge_pill", { name: first.name })}
          {more > 0 ? ` +${more}` : ""}
        </span>
        <ChevronDown aria-hidden="true" className="size-3.5 shrink-0" />
      </button>
    </Popover>
  );
}

export type ComposerProps = {
  value: string;
  onChange: (value: string) => void;
  /** Sends the current value (the caller clears it). Never called with an empty draft. */
  onSubmit: () => void;
  /**
   * Why the question cannot be sent now, besides an empty draft (the context
   * is full). Shown at the field and announced when the user tries; Send
   * stays enabled (ACCESSIBILITY.md, forms).
   */
  sendBlocked?: string | null;
  submissionHint?: string;
  /**
   * Nobody can answer here (no usable AI model): said under the field from
   * the start and read with it, and the reason every send stops. The field
   * and the footer stay usable, so a model can still be picked.
   */
  unavailable?: string | null;
  busy: boolean;
  /** Present while a send can still be cancelled before dispatch. */
  cancelSendLabel?: string;
  onStop: () => void;
  /** Persistent accessible name of the text field. */
  label: string;
  placeholder: string;
  attachments: Attachments;
  onOpenFileDialog: () => void;
  knowledge?: KnowledgeOrigin[];
  knowledgeMode?: ChatPartner["knowledgeMode"];
  /** Verktyg pill: a switch per capability and MCP server, and the personal chat's Skills. */
  tools?: ReactNode;
  /** Group chats: @-mention picker. */
  mention?: ReactNode;
  /** Personal assistant: model picker on the right. */
  modelSelector?: ReactNode;
  /** Context-usage bar, shown under the composer. */
  contextBar?: ReactNode;
  /** A passage quoted from a file or a view, sent as the opening lines of the question. */
  quote?: ComposerQuote | null;
  /** Menus the text field opens as their character is typed (the flow chat's references). */
  triggers?: ChatComposerTrigger[];
  /**
   * Small icon-only buttons above the text field. A function gets a way to
   * put text in the field (a "Referera" button that types "@").
   */
  headerActions?: ReactNode | ((input: ComposerInsert) => ReactNode);
  /** Controls after the pills in the footer (the flow chat's Fråga/Redigera picker). */
  footerActions?: ReactNode;
  variant?: "docked" | "start";
  inputRef?: Ref<ComposerHandle>;
  /** The field as something to insert into, while it is on screen. */
  onInput?: (input: ComposerInsert | null) => void;
  /**
   * No answer in the conversation yet (a phone's or tablet's docked start composer):
   * the line under the field, on checking an answer against its sources, has nothing
   * to apply to and is hidden. It keeps its room, so the field does not move when the
   * first answer brings it in.
   */
  beforeAnswer?: boolean;
};

export type ComposerQuote = {
  text: string;
  /** Where the text is from: the file, or what the view shows. */
  source: string;
  onRemove: () => void;
};

/** The quote waiting in the composer's drawer, with where it is from and a way to drop it. */
function ComposerQuoteCard({ quote }: { quote: ComposerQuote }) {
  const t = useTranslations();
  // No room for a quoted table itself here: its columns and size stand in.
  const table = tableQuoteSummary(quote.text);
  return (
    <div
      role="group"
      aria-label={t("chat_quote_label")}
      className="border-ax-accent bg-ax-surface rounded-ax-element flex items-start gap-2.5 border-s-2 py-2 ps-3 pe-1"
    >
      <TextQuote aria-hidden="true" className="text-ax-text-secondary mt-0.5 size-4 shrink-0" />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        {table ? (
          <>
            <p className="truncate text-[13.5px] leading-snug">{table.columns.join(" · ")}</p>
            <p className="text-ax-text-secondary text-xs">
              {table.rows === 1
                ? t("file_quote_table_row")
                : t("file_quote_table_rows", { count: table.rows })}
            </p>
          </>
        ) : (
          <p className="line-clamp-3 text-[13.5px] leading-snug whitespace-pre-wrap">
            {quote.text}
          </p>
        )}
        <p className="text-ax-text-secondary truncate text-xs">{quote.source}</p>
      </div>
      <button
        type="button"
        aria-label={t("chat_quote_remove")}
        onClick={quote.onRemove}
        className="text-ax-text-secondary hover:bg-ax-hover hover:text-ax-text focus-visible:outline-ring rounded-ax-element flex size-7 shrink-0 items-center justify-center focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:size-11"
      >
        <X className="size-3.5" aria-hidden="true" />
      </button>
    </div>
  );
}

/**
 * The chat composer (Astryx ChatComposer): drawer with attachment cards,
 * the text field, and a row with attach, the knowledge pill (accent tint,
 * clearly lighter than Send), tools, the model picker and send/stop. Files
 * can be dropped anywhere on it; the attach button is the non-drag
 * alternative (WCAG 2.5.7). Footer: data-sovereignty note.
 */
export function Composer({
  value,
  onChange,
  onSubmit,
  sendBlocked = null,
  submissionHint,
  unavailable = null,
  busy,
  cancelSendLabel,
  onStop,
  label,
  placeholder,
  attachments,
  onOpenFileDialog,
  knowledge = [],
  knowledgeMode,
  tools,
  mention,
  modelSelector,
  contextBar,
  quote = null,
  triggers,
  headerActions,
  footerActions,
  variant = "docked",
  inputRef,
  onInput,
  beforeAnswer = false
}: ComposerProps) {
  const t = useTranslations();
  // A touch screen has no Shift, Ctrl or Enter key to point at, and its
  // Return adds a line.
  const coarse = useMediaQuery("(pointer: coarse)");
  const waitingToSend = cancelSendLabel !== undefined;
  const announce = useAnnounce();
  const hintId = useId();
  const submissionId = useId();
  const problemId = useId();
  const unavailableId = useId();
  // What stopped the last send, shown at the field until the draft changes.
  const [problem, setProblem] = useState<string | null>(null);
  // The field's handle as state, so a control above the field can be given it
  // while rendering (a ref must not be read then).
  const [input, setInput] = useState<ComposerHandle | null>(null);
  const inputRefs = useMergedRefs(inputRef, setInput);
  useEffect(() => {
    onInput?.(waitingToSend ? null : input);
  }, [input, onInput, waitingToSend]);
  const tokenInput = triggers !== undefined;
  const Input = tokenInput ? ComposerInput : ComposerTextarea;
  const canAttach = !waitingToSend && attachments.maxFiles !== 0;
  const { dragging, handlers } = useFileDrop((files) => void attachments.addFiles(files), {
    enabled: canAttach && attachments.canAddMore
  });
  const hasAttachments = attachments.attachments.length > 0;

  const change = (next: string) => {
    if (waitingToSend) return;
    setProblem(null);
    onChange(next);
  };

  // Send is never disabled (decision 44): an attempt that cannot go says why
  // at the field, out loud, and leaves focus there to fix it.
  const send = () => {
    if (busy) return;
    if (unavailable) {
      // Already said at the field: said again out loud, with focus kept there.
      input?.focus();
      announce(unavailable);
      return;
    }
    const missing = value.trim() === "" ? t("chat_composer_empty") : sendBlocked;
    if (missing) {
      // Rendered first, so the field is read with its new description.
      revealProblems(() => setProblem(missing), input?.element ?? null);
      announce(missing);
      return;
    }
    setProblem(null);
    onSubmit();
  };

  return (
    // Toasts rise above the whole composer while focus is in it (toast-lift.ts),
    // so Send stays in view while the user types.
    <div
      // A size container: the pickers in the footer give way by the composer's own
      // width, which a side panel narrows on a wide screen.
      className="group/composer phone:gap-3 @container/composer flex w-full flex-col gap-2"
      data-clear-of-toasts=""
    >
      <div className="relative" {...handlers}>
        <ChatComposer
          value={value}
          onChange={change}
          // Submission runs through `send` (the field's Return keys and
          // the send button) so a blocked send never clears the field.
          onSubmit={send}
          onStop={onStop}
          isStopShown={busy}
          elevation="none"
          className={cn(
            "rounded-ax-chat [&>div:has(textarea,[contenteditable])]:shadow-ax-med",
            // On the start page the composer is the only thing on the page: the
            // faintest edge, and the shadow carries its shape.
            variant === "start" &&
              "[--color-border-emphasized:var(--color-border)] [&>div:has(textarea,[contenteditable])]:rounded-[1.375rem]"
          )}
          drawer={
            hasAttachments || quote ? (
              <ChatComposerDrawer label={t("attachments")}>
                <div className="flex w-full flex-col gap-2">
                  {quote && <ComposerQuoteCard quote={quote} />}
                  {hasAttachments && <ComposerAttachments attachments={attachments} />}
                </div>
              </ChatComposerDrawer>
            ) : undefined
          }
          headerActions={
            waitingToSend
              ? null
              : typeof headerActions === "function"
                ? input
                  ? headerActions(input)
                  : null
                : headerActions
          }
          input={
            <Input
              ref={inputRefs}
              label={label}
              describedBy={[
                problem && problemId,
                unavailable && unavailableId,
                submissionHint && submissionId,
                hintId
              ]
                .filter(Boolean)
                .join(" ")}
              invalid={problem !== null}
              waiting={waitingToSend}
              placeholder={waitingToSend ? t("chat_waiting_to_send") : placeholder}
              minRows={variant === "start" ? 2 : 1}
              rows={variant === "start" ? 2 : 1}
              triggers={triggers}
              returnSends={!coarse}
              onSend={send}
              onPasteFiles={(files) => void attachments.addFiles(files)}
              onBackspaceEmpty={() => {
                if (waitingToSend) return;
                const last = attachments.attachments.at(-1);
                if (last) attachments.removeAttachment(last.key);
              }}
            />
          }
          footerActions={
            // Named for `composer-crowded:` (globals.css), which counts the panels in it.
            <div data-composer-tools="" className="flex min-w-0 flex-wrap items-center gap-1">
              {canAttach && (
                <button
                  type="button"
                  aria-label={t("chat_attach_files")}
                  disabled={!attachments.canAddMore}
                  onClick={onOpenFileDialog}
                  // An icon like the pills beside it, with no ring of its own: a ringed plus
                  // was the largest thing in the footer for what is only attaching a file.
                  className={cn(
                    PILL_CLASS,
                    "text-ax-text-secondary hover:bg-ax-hover hover:text-ax-text size-8 justify-center px-0 pointer-coarse:size-11"
                  )}
                >
                  <Paperclip aria-hidden="true" className="size-4" />
                </button>
              )}
              <KnowledgePill knowledge={knowledge} mode={knowledgeMode} />
              {tools}
              {mention}
              {footerActions}
            </div>
          }
          sendActions={modelSelector}
          sendButton={
            <Button
              label={cancelSendLabel ?? t(busy ? "stop_generating" : "send_message")}
              // The keys live on the button they stand for: beside it, with Verktyg,
              // Skills and a reasoning level, they crowded the row into two at 720 px.
              // A touch screen's Return makes a line; the field's description says so.
              tooltip={busy || coarse ? undefined : t("chat_send_tooltip")}
              isIconOnly={!waitingToSend}
              variant="primary"
              size={waitingToSend ? "sm" : "md"}
              icon={
                busy ? (
                  <Square aria-hidden="true" className="size-3.5 fill-current" />
                ) : (
                  <ArrowUp aria-hidden="true" className="size-[17px]" strokeWidth={2.3} />
                )
              }
              onClick={busy ? onStop : send}
              className={cn(
                "shrink-0",
                !waitingToSend && "size-[34px] rounded-full pointer-coarse:size-11"
              )}
            />
          }
        />
        {dragging && (
          <div
            aria-hidden="true"
            className="border-ax-accent bg-ax-accent-muted text-ax-text-accent rounded-ax-chat pointer-events-none absolute inset-0 z-10 flex items-center justify-center border-2 border-dashed text-sm font-semibold"
          >
            {t("chat_drop_files")}
          </div>
        )}
      </div>
      {problem && (
        <p id={problemId} className="text-ax-error flex items-center gap-1.5 px-1 text-xs">
          <CircleAlert aria-hidden="true" className="size-3.5 shrink-0" />
          {problem}
        </p>
      )}
      {unavailable && (
        <p
          id={unavailableId}
          className="text-ax-text-secondary flex items-center justify-center gap-1.5 px-1 text-center text-xs"
        >
          <TriangleAlert aria-hidden="true" className="size-3.5 shrink-0" />
          {unavailable}
        </p>
      )}
      {submissionHint && (
        <p id={submissionId} className="text-ax-text-secondary px-1 text-sm">
          {submissionHint}
        </p>
      )}
      <span id={hintId} className="sr-only">
        {t(
          waitingToSend
            ? "chat_waiting_to_send"
            : coarse
              ? "chat_composer_hint_touch"
              : "chat_composer_hint"
        )}
      </span>
      {contextBar}
      {/* Not shown on the start view, which holds the greeting and the field only. Under a
          docked field (a phone, a tablet) it keeps its room there, so the field stays where
          it is when the conversation starts and the line appears. */}
      {variant === "start" ? null : (
        <p
          aria-hidden={beforeAnswer || undefined}
          className={cn("text-ax-text-secondary text-center text-xs", beforeAnswer && "invisible")}
        >
          {t("chat_check_sources_hint")}
        </p>
      )}
    </div>
  );
}
