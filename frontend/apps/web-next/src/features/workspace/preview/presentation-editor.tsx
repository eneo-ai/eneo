import { IconButton } from "@astryxdesign/core/IconButton";
import { Button } from "@astryxdesign/core/Button";
import { MessageSquarePlus, X } from "lucide-react";
import { LoadingState } from "@/components/composites/loading-state";
import { useSlidePreview } from "./use-slide-preview";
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
import type { FilePreviewContentHandle } from "./file-preview-content";
import type { Deck, RejectedDeck, SlideProblem } from "./presentation";
import { PresentationField } from "./presentation-field";
import { PresentationLayoutMenu } from "./presentation-layout-menu";
import { PresentationNavigation } from "./presentation-navigation";
import { PresentationStage } from "./presentation-stage";
import { PresentationTable } from "./presentation-table";
import type { PreviewPassage } from "./preview-kind";
import {
  parseSlideLocator,
  sameSlideReference,
  slidePlace,
  slideTitle,
  type SlideReference
} from "./slide-reference";
import { cn } from "@/lib/utils";

/** What each kind of part is called. */
const PART_NAMES = {
  title: "presentation_part_title",
  text: "presentation_part_text",
  bullets: "presentation_part_bullets",
  table: "presentation_part_table",
  image: "presentation_part_image"
} as const;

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

  // Every change to the content goes through here: `write` puts it in the deck.
  function edit(write: () => void) {
    write();
    const result = JSON.stringify(deck);
    setSerialized(result);
    onChange?.(result);
  }

  function field(
    key: string,
    label: string,
    value: string,
    write: (text: string) => void,
    describedBy?: string
  ) {
    return (
      <PresentationField
        key={key}
        label={label}
        value={value}
        describedBy={describedBy}
        editable={editable}
        isActive={active === key}
        onActivate={() => setActive(key)}
        onEdit={(text) => edit(() => write(text))}
        onSave={onSave}
      />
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
      const rows = item.table;
      return part(
        item.slot,
        label,
        <PresentationTable
          label={label}
          rows={rows}
          describedBy={described}
          editable={editable}
          fieldKey={key}
          active={active}
          onActivate={setActive}
          onEditCell={(row, column, text) =>
            edit(() => {
              rows[row]![column] = text;
            })
          }
          onSave={onSave}
        />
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
  const pickedIndex = slide.fields.findIndex((item) => item.slot === picked);
  const pickedItem = showFields ? undefined : slide.fields[pickedIndex];
  const reachable = slide.fields.filter((item) =>
    areas.some((area) => area.slot === item.slot)
  ).length;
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
      <PresentationNavigation
        deck={deck}
        index={index}
        position={position}
        askedSlide={context?.slide}
        onNavigate={navigate}
      >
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
      </PresentationNavigation>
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
          <PresentationLayoutMenu
            layouts={layouts}
            current={{ id: slide.layout, name: layoutName }}
            onChoose={(layout) => asksLayout(slide.id, layout)}
          />
        )}
        {!showFields &&
          (drawn ? (
            <PresentationStage
              ref={stage}
              drawn={drawn}
              alt={position + " · " + (slideTitle(deck, slide) || slide.layout)}
              fields={slide.fields}
              areas={areas}
              picked={picked}
              nameOf={partName}
              isAsked={(slot) => sameSlideReference(context, { slide: slide.id, slot })}
              isRefused={(slot) => problemOf(slot) !== null}
              behind={behind}
              onPick={pick}
              onError={() => setBroken(drawn.url)}
            />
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
