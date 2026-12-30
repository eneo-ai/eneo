import { DropdownMenu, DropdownMenuItem } from "@astryxdesign/core/DropdownMenu";
import { IconButton } from "@astryxdesign/core/IconButton";
import { Button } from "@astryxdesign/core/Button";
import { Check, ChevronLeft, ChevronRight, MessageSquarePlus, X } from "lucide-react";
import { LoadingState } from "@/components/composites/loading-state";
import { useSlidePreview } from "./use-slide-preview";
import { Selector } from "@astryxdesign/core/Selector";
import {
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow
} from "@astryxdesign/core/Table";
import { Node } from "@tiptap/core";
import Paragraph from "@tiptap/extension-paragraph";
import { UndoRedo } from "@tiptap/extensions";
import { EditorContent, useEditor } from "@tiptap/react";
import {
  useEffect,
  useEffectEvent,
  useId,
  useImperativeHandle,
  useRef,
  useState,
  type ReactNode,
  type Ref
} from "react";
import { useTranslations } from "use-intl";
import { Table } from "@/components/astryx/table";
import { useNonce } from "@/components/providers/nonce";
import type { FilePreviewContentHandle } from "./file-preview-content";
import type { Deck, RejectedDeck, SlideProblem } from "./presentation";
import type { PreviewPassage } from "./preview-kind";
import {
  parseSlideLocator,
  sameSlideReference,
  slidePlace,
  slideTitle,
  type SlideReference
} from "./slide-reference";
import { cn } from "@/lib/utils";

type FieldProps = {
  label: string;
  value: string;
  /** The id of a message about the field, such as why its text was not saved. */
  describedBy?: string;
  onEdit: (value: string) => void;
  onSave?: () => void;
};

// A placeholder owns the formatting. Only paragraphs and text cross this boundary.
/** What each kind of part is called. */
const PART_NAMES = {
  title: "presentation_part_title",
  text: "presentation_part_text",
  bullets: "presentation_part_bullets",
  table: "presentation_part_table",
  image: "presentation_part_image"
} as const;

const percent = (part: number) => `${Number((part * 100).toFixed(3))}%`;

const extensions = [
  Node.create({ name: "doc", topNode: true, content: "paragraph+" }),
  Paragraph,
  Node.create({ name: "text", group: "inline" }),
  UndoRedo
];

function ActiveField({ label, value, describedBy, onEdit, onSave }: FieldProps) {
  const nonce = useNonce();
  const editor = useEditor({
    extensions,
    injectNonce: nonce,
    autofocus: "end",
    content: {
      type: "doc",
      content: value.split("\n").map((line) => ({
        type: "paragraph",
        content: line ? [{ type: "text", text: line }] : []
      }))
    },
    editorProps: {
      attributes: {
        role: "textbox",
        "aria-label": label,
        "aria-multiline": "true",
        ...(describedBy ? { "aria-describedby": describedBy } : {}),
        class:
          "min-h-11 p-2 whitespace-pre-wrap wrap-anywhere rounded-ax-element focus:outline-ring focus:outline-2"
      },
      handleKeyDown: (_, event) => {
        if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "s") return false;
        event.preventDefault();
        onSave?.();
        return true;
      }
    },
    onUpdate: ({ editor }) => {
      const lines: string[] = [];
      editor.state.doc.forEach((paragraph) => lines.push(paragraph.textContent));
      onEdit(lines.join("\n"));
    }
  });
  return <EditorContent editor={editor} />;
}

type Props = {
  source: string;
  bytes: ArrayBuffer;
  initialSlide?: string;
  onSlideChange?: (id: string) => void;
  images: Record<string, string>;
  edits?: string | null;
  editable: boolean;
  /** The content after each change, also when it is back to what was saved: the owner compares. */
  onChange?: (text: string) => void;
  onSave?: () => void;
  /** The slides drawn are of an earlier state than the content: edits are being saved. */
  behind?: boolean;
  /**
   * The content saved as the version on show, when it was saved from here:
   * `source` is that of an earlier version until the saved one has loaded.
   */
  saved?: string | null;
  /** What the last save refused; the slots of it that do not fit are marked until changed. */
  rejected?: RejectedDeck | null;
  /**
   * The slide, or part of one, the reader's next question is about. It is
   * marked where it stands and never follows the slide on show.
   */
  context?: SlideReference | null;
  /** Makes a slide, or a part of one, what the next question is about. */
  onAsk?: (reference: SlideReference) => void;
  /**
   * Asks for another of the template's layouts for a slide. The assistant
   * makes the change: it moves the content to the new layout's places.
   */
  onAskLayout?: (slide: string, layout: { id: string; name: string }) => void;
  /** A slide, or a part of one, asked to be shown: the editor goes there once. */
  highlight?: PreviewPassage | null;
  ref?: Ref<FilePreviewContentHandle>;
};

export function PresentationEditor({
  source,
  bytes,
  initialSlide,
  onSlideChange,
  images,
  edits,
  editable,
  onChange,
  onSave,
  behind = false,
  saved = null,
  rejected = null,
  context = null,
  onAsk,
  onAskLayout,
  highlight = null,
  ref
}: Props) {
  const t = useTranslations();
  const messageId = useId();
  const [serialized, setSerialized] = useState(edits ?? saved ?? source);
  // A save hands the editor the version it made, in place. Content the reader
  // has changed since stays theirs; saved content follows the file.
  const [base, setBase] = useState(source);
  if (base !== source) {
    setBase(source);
    if (edits == null) setSerialized(saved ?? source);
  }
  const [slideId, setSlideId] = useState(initialSlide);
  const [active, setActive] = useState<string | null>(null);
  const deck: Deck = JSON.parse(serialized);
  const index = Math.max(
    0,
    deck.slides.findIndex((s) => s.id === slideId)
  );
  const slide = deck.slides[index]!;
  const drawn = useSlidePreview(bytes, index);
  const preview = drawn ? drawn.url : drawn;
  // The slide is drawn with its parts to pick on it; `editing` shows the
  // parts as a list instead, as when the slide cannot be drawn.
  const [editing, setEditing] = useState(false);
  // The part picked on the drawn slide: it is edited right under the slide.
  const [picked, setPicked] = useState<number | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  const dock = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const page = useRef<HTMLDivElement>(null);
  // A table asked to be shown: its first cell takes the focus once it is listed.
  const focusTable = useRef<number | null>(null);
  // The part whose place on the slide gets the focus back when it is closed.
  const closed = useRef<number | null>(null);
  // A slide asked to be shown is gone to once per request; after that the
  // reader moves freely and the mark stays where it was put.
  const [revealed, setRevealed] = useState<PreviewPassage | null>(null);
  if (highlight !== revealed) {
    setRevealed(highlight);
    const target = parseSlideLocator(highlight?.locator);
    if (target && deck.slides.some((item) => item.id === target.slide)) {
      setSlideId(target.slide);
      setActive(null);
      // A part of a slide is opened under the slide, or marked in the list.
      setPicked(typeof target.slot === "number" ? target.slot : null);
    }
  }
  const pointed = parseSlideLocator(revealed?.locator);
  const shownId = slide.id;
  const reportSlide = useEffectEvent(() => onSlideChange?.(shownId));
  useEffect(() => {
    if (revealed) reportSlide();
  }, [revealed]);
  const [broken, setBroken] = useState<string | null>(null);
  const unavailable = preview === null || (preview && broken === preview);
  const showFields = unavailable || editing;
  const position = t("presentation_slide", { number: index + 1, total: deck.slides.length });

  // A table or a picture has no text to put the caret in: the part itself
  // takes the focus when it opens. A part closed from the keyboard gives the
  // focus back to its place on the slide.
  useEffect(() => {
    if (picked !== null) {
      if (!dock.current?.contains(document.activeElement)) dock.current?.focus();
      return;
    }
    const slot = closed.current;
    closed.current = null;
    if (slot !== null) {
      stage.current?.querySelector<HTMLElement>(`[data-slot="${slot}"]`)?.focus();
    }
  }, [picked]);

  // Runs after every render: the slide asked for may not be on show in the first.
  useEffect(() => {
    const slot = focusTable.current;
    const cell =
      slot === null
        ? null
        : list.current?.querySelector<HTMLElement>(`[data-part="${slot}"] :is(th, td) button`);
    if (!cell) return;
    focusTable.current = null;
    cell.focus();
  });

  function pick(slot: number) {
    const item = slide.fields.find((candidate) => candidate.slot === slot);
    setPicked(slot);
    // Text opens for typing at once; a table opens with its cells to pick.
    setActive(item && (item.text != null || item.bullets) ? String(slot) : null);
  }
  function closePart(returnFocus: boolean) {
    closed.current = returnFocus ? picked : null;
    setPicked(null);
    setActive(null);
  }

  // Escape closes the part, not the panel around it.
  const escape = useEffectEvent(() => closePart(true));
  useEffect(() => {
    const element = dock.current;
    if (picked === null || !element) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      escape();
    };
    element.addEventListener("keydown", onKeyDown);
    return () => element.removeEventListener("keydown", onKeyDown);
  }, [picked]);

  function navigate(next: number) {
    if (next < 0 || next >= deck.slides.length) return;
    setActive(null);
    setPicked(null);
    const id = deck.slides[next]!.id;
    setSlideId(id);
    onSlideChange?.(id);
  }

  useImperativeHandle(
    ref,
    () => ({
      getContent: () => serialized,
      resetEditor: () => {
        setActive(null);
        setPicked(null);
        setSerialized(saved ?? source);
        setEditing(false);
      },
      showSlide: (number, slot) => {
        const target = (JSON.parse(serialized) as Deck).slides[number - 1];
        if (!target) return;
        const item = target.fields.find((field) => field.slot === slot);
        // Text opens with the caret in it; a table takes the focus in its first cell.
        const opens = slot === "notes" || (item && (item.text != null || item.bullets));
        setActive(opens ? String(slot) : null);
        focusTable.current = item?.table ? item.slot : null;
        setPicked(null);
        setSlideId(target.id);
        onSlideChange?.(target.id);
        setEditing(true);
        // A field takes the focus as it opens. One already open here stays as it is.
        if (opens && target.id === shownId && active === String(slot)) {
          page.current
            ?.querySelector<HTMLElement>(`[data-part="${slot}"] [role="textbox"]`)
            ?.focus();
        }
      }
    }),
    [serialized, source, saved, onSlideChange, active, shownId]
  );

  // A slot is marked while it still holds what the save refused: the mark
  // goes as soon as the reader changes it.
  const refused = rejected ? (JSON.parse(rejected.content) as Deck).slides[index] : undefined;
  function problemOf(slot: SlideProblem["slot"]) {
    const problem = rejected?.problems.find((p) => p.slide === index + 1 && p.slot === slot);
    if (!problem) return null;
    const contentOf = (from?: Deck["slides"][number]) =>
      slot === "notes" ? from?.notes : from?.fields.find((f) => f.slot === slot);
    const now = contentOf(slide);
    const then = contentOf(refused);
    return JSON.stringify(now) === JSON.stringify(then) ? problem : null;
  }
  const problemId = (slot: SlideProblem["slot"]) => `${messageId}-${slot}`;
  function problemMessage(slot: SlideProblem["slot"]) {
    const problem = problemOf(slot);
    if (!problem) return null;
    return (
      <p id={problemId(slot)} className="text-ax-error px-2 text-sm font-normal">
        {t(
          slot === "notes"
            ? "presentation_notes_too_long"
            : problem.kind === "table_too_large"
              ? "presentation_table_too_large"
              : "presentation_field_too_long"
        )}
      </p>
    );
  }

  const asks = editable ? onAsk : undefined;
  // The template's layouts, as the presentation lists them. One written
  // before it listed them all names only the layouts its slides use.
  const layouts = Object.entries(deck.layout_names ?? {}).map(([id, name]) => ({ id, name }));
  const layoutName = deck.layout_names?.[slide.layout] ?? slide.layout;
  const asksLayout = editable && layouts.length > 1 ? onAskLayout : undefined;
  const contextNumber = context
    ? deck.slides.findIndex((item) => item.id === context.slide) + 1
    : 0;
  // One part of the slide: its content, the button that makes it what the
  // next question is about, and the marks of a part that is.
  function part(slot: number | "notes", name: string, body: ReactNode, className?: string) {
    const reference: SlideReference = { slide: slide.id, slot };
    const asked = sameSlideReference(context, reference);
    return (
      <div
        key={String(slot)}
        data-part={slot}
        className={cn(
          "space-y-1",
          (asked || sameSlideReference(pointed, reference)) && "border-ax-accent border-s-2 ps-2"
        )}
      >
        <div className="flex items-start gap-1">
          <div className={cn("min-w-0 flex-1", className)}>{body}</div>
          {asks && (
            <IconButton
              label={t("presentation_ask_part", { name })}
              icon={<MessageSquarePlus />}
              variant="ghost"
              size="sm"
              onClick={() => asks(reference)}
            />
          )}
        </div>
        {asked && (
          <p className="text-ax-text-secondary px-2 text-xs">{t("presentation_in_question")}</p>
        )}
        {problemMessage(slot)}
      </div>
    );
  }

  // At most one editor is mounted, even on a slide with hundreds of cells.
  // Change on activation, not on blur, to keep the next click target in place.
  function field(
    key: string,
    label: string,
    value: string,
    write: (text: string) => void,
    describedBy?: string
  ) {
    if (!editable) return <p className="p-2 wrap-anywhere whitespace-pre-wrap">{value}</p>;
    if (active === key) {
      return (
        <ActiveField
          key={key}
          label={label}
          value={value}
          describedBy={describedBy}
          onSave={onSave}
          onEdit={(text) => {
            write(text);
            const result = JSON.stringify(deck);
            setSerialized(result);
            onChange?.(result);
          }}
        />
      );
    }
    return (
      <button
        type="button"
        className="rounded-ax-element hover:bg-ax-hover focus-visible:outline-ring min-h-11 w-full p-2 text-start wrap-anywhere whitespace-pre-wrap focus-visible:outline-2"
        aria-label={label + " " + value}
        aria-describedby={describedBy}
        onClick={() => setActive(key)}
      >
        {value || label}
      </button>
    );
  }

  // What a part is to the reader: its kind, as "Rubrik" or "Punktlista".
  const partName = (slot: number) => {
    const kind = slidePlace(deck, { slide: slide.id, slot })?.kind;
    return kind && kind !== "slide" && kind !== "notes"
      ? t(PART_NAMES[kind])
      : t("presentation_field", {
          number: slide.fields.findIndex((item) => item.slot === slot) + 1
        });
  };

  // One field of the slide, as it is edited: in the list, and under the
  // drawn slide for the part picked on it.
  function fieldPart(item: Deck["slides"][number]["fields"][number], i: number) {
    const key = String(item.slot);
    const label = t("presentation_field", { number: i + 1 });
    const described = problemOf(item.slot) ? problemId(item.slot) : undefined;
    if (item.text != null)
      return part(
        item.slot,
        label,
        field(
          key,
          label,
          item.text,
          (v) => {
            item.text = v;
          },
          described
        ),
        item.slot === 0 ? "text-xl font-semibold" : undefined
      );
    if (item.bullets)
      return part(
        item.slot,
        label,
        <>
          <p className="text-ax-text-secondary px-2 text-sm">{t("presentation_bullets")}</p>
          {field(
            key,
            label + " · " + t("presentation_bullets"),
            item.bullets.join("\n"),
            (v) => {
              item.bullets = v.split("\n");
            },
            described
          )}
        </>
      );
    if (item.table) {
      const cells = (row: string[], r: number) =>
        row.map((cell, c) => {
          const content = field(
            `${key}.${r}.${c}`,
            label + " · " + t("presentation_cell", { row: r + 1, column: c + 1 }),
            cell,
            (v) => {
              row[c] = v;
            },
            // Said once, at the cell the focus is sent to.
            r === 0 && c === 0 ? described : undefined
          );
          return r === 0 ? (
            <TableHeaderCell key={c} scope="col" className="min-w-32">
              {content}
            </TableHeaderCell>
          ) : (
            <TableCell key={c}>{content}</TableCell>
          );
        });
      return part(
        item.slot,
        label,
        <Table aria-label={label} aria-describedby={described}>
          <TableHeader>
            <TableRow>{cells(item.table[0] ?? [], 0)}</TableRow>
          </TableHeader>
          <TableBody>
            {item.table.slice(1).map((row, r) => (
              <TableRow key={r}>{cells(row, r + 1)}</TableRow>
            ))}
          </TableBody>
        </Table>
      );
    }
    if (item.image && images[item.image])
      return part(
        item.slot,
        label,
        <img
          className="max-h-64 max-w-full object-contain"
          src={images[item.image]}
          // Empty on purpose for decoration; a deck from before it could be said has none.
          alt={item.alt ?? t("presentation_image", { number: i + 1 })}
        />
      );
    return null;
  }

  // On the drawn slide a part is picked where it stands. Only the latest
  // version is edited, and only parts whose place the file gives.
  const areas = editable && drawn && !showFields ? drawn.areas : [];
  const areaOf = (slot: number) => areas.find((area) => area.slot === slot);
  // A smaller part lies over a larger one: a title on a full-page picture can
  // be picked. The order in the page, and so for the keyboard, is the slide's.
  const layerOf = (own: (typeof areas)[number]) =>
    areas.filter((area) => area.width * area.height > own.width * own.height).length;
  const pickedIndex = slide.fields.findIndex((item) => item.slot === picked);
  const pickedItem = showFields ? undefined : slide.fields[pickedIndex];
  const reachable = slide.fields.filter((item) => areaOf(item.slot)).length;
  const notes = (showFields || editable || slide.notes) && (
    <div>
      <h3 className="text-ax-text-secondary px-2 text-sm font-medium">{t("presentation_notes")}</h3>
      {editable || showFields ? (
        part(
          "notes",
          t("presentation_notes"),
          field(
            "notes",
            t("presentation_notes"),
            slide.notes ?? "",
            (v) => {
              slide.notes = v;
            },
            problemOf("notes") ? problemId("notes") : undefined
          )
        )
      ) : (
        <p className="p-2 wrap-anywhere whitespace-pre-wrap">{slide.notes}</p>
      )}
    </div>
  );

  return (
    // In a short window (400% zoom, a phone on its side) the controls scroll
    // away with the slide: kept in place they would leave it no room.
    <div className="short:overflow-y-auto flex min-h-0 min-w-0 flex-1 flex-col gap-3 p-3">
      <Selector
        label={t("presentation_slides")}
        width="100%"
        value={slide.id}
        options={deck.slides.map((item, i) => ({
          value: item.id,
          label:
            `${i + 1} · ${slideTitle(deck, item) || item.id}` +
            (context?.slide === item.id ? ` (${t("presentation_in_question_short")})` : "")
        }))}
        onChange={(id) => navigate(deck.slides.findIndex((item) => item.id === id))}
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <IconButton
            label={t("presentation_previous")}
            icon={<ChevronLeft />}
            variant="ghost"
            size="sm"
            isDisabled={index === 0}
            onClick={() => navigate(index - 1)}
          />
          <span aria-live="polite" className="text-ax-text-secondary text-sm tabular-nums">
            {position}
          </span>
          <IconButton
            label={t("presentation_next")}
            icon={<ChevronRight />}
            variant="ghost"
            size="sm"
            isDisabled={index === deck.slides.length - 1}
            onClick={() => navigate(index + 1)}
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {asks && (
            <Button
              size="sm"
              variant="secondary"
              icon={<MessageSquarePlus className="size-4" />}
              label={t("presentation_ask_slide")}
              onClick={() => asks({ slide: slide.id, slot: null })}
            />
          )}
          {!unavailable && (
            <Button
              size="sm"
              variant="secondary"
              label={
                editing
                  ? t("presentation_preview")
                  : editable
                    ? t("presentation_edit")
                    : t("presentation_read")
              }
              onClick={() => {
                setActive(null);
                setPicked(null);
                setEditing(!editing);
              }}
            />
          )}
        </div>
      </div>
      {contextNumber > 0 && (
        // Where the question's slide is, whichever slide is on show.
        <p className="text-ax-text-secondary px-1 text-sm">
          {context!.slide === slide.id
            ? t(
                context!.slot === null
                  ? "presentation_question_this_slide"
                  : "presentation_question_this_part"
              )
            : t("presentation_question_other_slide", { number: contextNumber })}
        </p>
      )}
      <div
        key={slide.id}
        ref={page}
        className="short:flex-none short:overflow-visible min-h-0 flex-1 space-y-3 overflow-auto p-1"
      >
        {unavailable && (
          <p role="status" className="text-ax-text-secondary text-sm">
            {t("presentation_no_preview")}
          </p>
        )}
        {asksLayout && (
          <div>
            <DropdownMenu
              placement="below"
              alignment="start"
              menuWidth={320}
              menuMaxHeight={360}
              hasChevron
              button={{
                label: `${t("presentation_layout")}: ${layoutName}`,
                variant: "ghost",
                size: "sm"
              }}
              header={
                // The menu is as wide as its layouts' names: the hint wraps
                // inside that width and never widens the menu past the panel.
                <p className="text-ax-text-secondary w-0 min-w-full px-3 py-2 text-sm">
                  {t("presentation_layout_menu_hint")}
                </p>
              }
            >
              {layouts.map((layout) => {
                const current = layout.id === slide.layout;
                return (
                  <DropdownMenuItem
                    key={layout.id}
                    icon={
                      current ? (
                        <Check className="size-4" />
                      ) : (
                        <span className="size-4" aria-hidden="true" />
                      )
                    }
                    label={layout.name}
                    description={current ? t("presentation_layout_current") : undefined}
                    isDisabled={current}
                    onClick={() => asksLayout(slide.id, layout)}
                  />
                );
              })}
            </DropdownMenu>
          </div>
        )}
        {!showFields &&
          (drawn ? (
            // The slide in its own shape, as wide as the panel but never so
            // tall that the part picked on it falls out of view.
            <div
              ref={stage}
              className="relative isolate mx-auto w-full"
              style={{
                aspectRatio: String(drawn.ratio),
                maxWidth: `calc(60dvh * ${drawn.ratio})`
              }}
            >
              <img
                src={drawn.url}
                alt={position + " · " + (slideTitle(deck, slide) || slide.layout)}
                className="bg-ax-sunken absolute inset-0 size-full"
                onError={() => setBroken(drawn.url)}
              />
              {slide.fields.map((item) => {
                const area = areaOf(item.slot);
                if (!area) return null;
                const text =
                  item.text ?? item.bullets?.join(", ") ?? item.table?.[0]?.join(", ") ?? "";
                const name = partName(item.slot);
                const asked = sameSlideReference(context, { slide: slide.id, slot: item.slot });
                return (
                  <button
                    key={item.slot}
                    type="button"
                    data-slot={item.slot}
                    aria-label={t("presentation_edit_part", {
                      name: text ? `${name}: ${text.slice(0, 80)}` : name
                    })}
                    aria-expanded={picked === item.slot}
                    className={cn(
                      "rounded-ax-inner hover:bg-ax-hover focus-visible:outline-ring absolute min-h-6 min-w-6 cursor-pointer outline-offset-1 hover:outline-2 focus-visible:outline-2",
                      "outline-ax-accent pointer-coarse:outline-1 pointer-coarse:outline-dashed",
                      (picked === item.slot || asked) && "outline-2",
                      asked && picked !== item.slot && "outline-dashed",
                      problemOf(item.slot) && "outline-ax-error outline-2"
                    )}
                    style={{
                      left: percent(area.x),
                      top: percent(area.y),
                      width: percent(area.width),
                      height: percent(area.height),
                      zIndex: layerOf(area)
                    }}
                    onClick={() => pick(item.slot)}
                  />
                );
              })}
              {(behind || drawn.stale) && (
                // On the slide, not above it: nothing moves under the reader
                // while they type. Seen, not announced: it comes and goes with
                // every save, and the panel says when one is done.
                <p className="bg-ax-surface text-ax-text-secondary absolute inset-x-0 bottom-0 z-50 px-2 py-1 text-xs">
                  {t("presentation_saved_preview")}
                </p>
              )}
            </div>
          ) : (
            <LoadingState variant="text" rows={5} />
          ))}
        {!showFields && pickedItem && (
          <div
            ref={dock}
            role="group"
            aria-label={partName(pickedItem.slot)}
            tabIndex={-1}
            className="rounded-ax-element border-ax-border focus-visible:outline-ring space-y-1 border p-2 focus-visible:outline-2"
          >
            <div className="flex items-center justify-between gap-2 ps-2">
              <h3 className="text-ax-text-secondary text-sm font-medium">
                {partName(pickedItem.slot)}
              </h3>
              <IconButton
                label={t("presentation_close_part")}
                icon={<X />}
                variant="ghost"
                size="sm"
                onClick={() => closePart(true)}
              />
            </div>
            {fieldPart(pickedItem, pickedIndex)}
          </div>
        )}
        {!showFields && editable && drawn && !pickedItem && (
          <p className="text-ax-text-secondary px-2 text-sm">
            {reachable === 0
              ? t("presentation_slide_hint_list")
              : reachable < slide.fields.length
                ? t("presentation_slide_hint_some")
                : t("presentation_slide_hint")}
          </p>
        )}
        {showFields && (
          <>
            {!asksLayout && (
              <p className="text-ax-text-secondary text-sm">
                {t("presentation_layout")} · {layoutName}
              </p>
            )}
            <div ref={list} className="rounded-ax-element border-ax-border space-y-3 border p-3">
              {slide.fields.map(fieldPart)}
            </div>
          </>
        )}
        {notes}
        {showFields && editable && (
          <p className="text-ax-text-secondary px-2 text-sm">{t("presentation_help")}</p>
        )}
      </div>
    </div>
  );
}
