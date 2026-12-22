import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { DropdownMenu, DropdownMenuItem } from "@astryxdesign/core/DropdownMenu";
import { IconButton } from "@astryxdesign/core/IconButton";
import { ToggleButton } from "@astryxdesign/core/ToggleButton";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useQuery } from "@tanstack/react-query";
import { Check, Diff, Download, FileText, History, RotateCcw } from "lucide-react";
import { useLocale, useTranslations } from "use-intl";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ClientTime } from "@/components/composites/client-time";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { FileKindIcon } from "@/features/chat/attachments";
import {
  FilePreviewContent,
  type FilePreviewContentHandle
} from "@/features/workspace/preview/file-preview-content";
import type { PreviewFile } from "@/features/workspace/preview/preview-kind";
import { errorReferenceLines, getErrorMessage } from "@/lib/api/errors";
import { formatBytes } from "@/lib/format";
import { useFocusRescue } from "@/lib/focus-rescue";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { DocumentExport } from "./document-export";
import { saveFailureKindOf, type DocumentSaver, type SaveFailure } from "./document-saver";
import { downloadDocument } from "./download-document";
import { DraftPreview } from "./draft-preview";
import { ExportMenu } from "./export-menu";
import { displayFileName } from "./panel-contents-list";
import { PanelFrame, type PanelMaximise, type PanelSwitcher } from "./panel-frame";
import type { SidePanelStore } from "./side-panel-store";
import { slidePlaceLabel } from "./slide-place-label";

const extensionOf = (name: string) => {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toUpperCase() : "";
};

/**
 * A file in the side panel: the document being written, a loaded file with
 * its versions and export, or the reason it cannot be shown. The content
 * holds per-file state (the active sheet, a rendered frame, the selection),
 * so a replacement is prepared beside it and swapped in once ready.
 *
 * The header holds navigation and identity, so the title keeps its width
 * whatever the document can do. A document row beneath it holds what applies
 * to the document: its versions and export, or, while there are unsaved
 * edits, the save bar in their place.
 */
export function FilePanel({
  panel,
  versionsOf,
  exportOf,
  saverOf,
  isBeingAnswered,
  switcher,
  maximise,
  narrow
}: {
  panel: SidePanelStore;
  /** Every version of the document a file belongs to, oldest first. */
  versionsOf: (file: PreviewFile) => PreviewFile[];
  /** How a file is exported, for a document that can be; null for any other file. */
  exportOf: (file: PreviewFile) => DocumentExport | null;
  /** How a reader's edit of a file is saved, for a document that can be edited; null for any other file. */
  saverOf: (file: PreviewFile) => DocumentSaver | null;
  /** Whether the answer that makes a file is still being written; the file can be edited after that. */
  isBeingAnswered?: (file: PreviewFile) => boolean;
  switcher: PanelSwitcher | null;
  maximise: PanelMaximise | null;
  /** Shown as a sheet over the conversation, where there is less room. */
  narrow: boolean;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const announce = useAnnounce();
  // The notice of a failed save goes with what is pressed in it: the focus
  // then moves on to the document it was about.
  const rescue = useFocusRescue();
  const body = useRef<HTMLDivElement>(null);
  const firstControl = () =>
    body.current?.querySelector<HTMLElement>("button:not([disabled]), [role=textbox]") ?? null;
  const [downloading, setDownloading] = useState(false);
  // Shared through the panel, so a save in flight keeps its document
  // read-only across a remount of the panel.
  const saving = panel.saving;
  // The content components by file, for the document text the reader has edited.
  const [contents] = useState(() => new Map<string, FilePreviewContentHandle>());
  // Stay on the same slide when the saved version replaces the one being edited.
  const [positionInDeck, setPositionInDeck] = useState<{ fileId: string; slide: string } | null>(
    null
  );

  // Keep the existing renderer mounted while its replacement is prepared.
  const keepingFile = !!panel.file && !!panel.content && panel.status === "ready";
  const draft = keepingFile ? null : panel.draft;
  const updating = keepingFile && (!!panel.draft || !!panel.replacementFile);
  const nextTitle =
    panel.replacementFile?.name || panel.draft?.title || t("file_preview_untitled_document");
  const file = draft ? null : panel.file;

  const bytes = file ? (file.original_size ?? file.size) : 0;
  const title = draft
    ? draft.title || t("file_preview_untitled_document")
    : file
      ? displayFileName(file)
      : "";

  const versions = file ? versionsOf(file) : [];
  const position = versions.findIndex((version) => version.id === file?.id);
  const earlier = position > 0 ? versions[position - 1] : null;
  const later = position >= 0 && position < versions.length - 1 ? versions[position + 1] : null;
  const latest = later ? versions[versions.length - 1] : null;
  // The type and size under the title; a draft and an older version say
  // something else there.
  const detail = (() => {
    if (draft || latest || !file) return undefined;
    const size = `${extensionOf(file.name)}${bytes > 0 ? ` · ${formatBytes(bytes, locale)}` : ""}`;
    return file.revises_file_id ? `${size} · ${t("file_preview_edited_by_you")}` : size;
  })();

  const exporting = file ? exportOf(file) : null;
  const content = panel.content;
  // The latest version of a Markdown document is edited in place. Edits stay
  // in the editor; one save makes one new version. While it is saved the
  // document is read-only: the version saved is the text as it stood when the
  // reader asked, and a keystroke meanwhile would be lost with the editor.
  const saver = file ? saverOf(file) : null;
  // Only the whole document can be edited: a preview cut short would be saved
  // as the whole document, and the part beyond the cut lost.
  const whole = content?.kind === "markdown" && !content.truncated;
  // A presentation saves its edits by itself, a moment after they are made,
  // and stays editable meanwhile: the save takes the content as it stood, and
  // what is typed during it is saved next.
  // The version it makes can be in the conversation before the panel has moved
  // on to it; that is no newer version to stop editing for.
  const autosaved = content?.kind === "pptx";
  const editable =
    !!saver && !!file && !draft && (autosaved ? !later || saving : whole && !later && !saving);
  const autosaves = editable && autosaved;
  // Said, so that a document that cannot be edited yet does not seem broken.
  const editableSoon = !!file && !latest && (autosaved || whole) && !!isBeingAnswered?.(file);
  const latestSaver = useRef(saver);
  useLayoutEffect(() => {
    latestSaver.current = saver;
  });
  useEffect(() => {
    if (!autosaves) return;
    panel.autosaveWith((text, from) => {
      const current = latestSaver.current;
      return current ? current.save(text, from) : Promise.reject(new Error("No saver"));
    });
    return () => panel.autosaveWith(null);
  }, [panel, autosaves]);
  // What this version changed against the one before it, when asked for.
  const comparable = !!earlier && content?.kind === "markdown" && !draft;
  const comparing = comparable && panel.showChanges;
  const previous = useQuery({
    queryKey: ["document-text", earlier?.id],
    queryFn: () => panel.loadText(earlier!),
    enabled: comparing && !!earlier,
    // Files never change; a version's text is read once.
    staleTime: Infinity
  });
  const previousMarkdown = comparing ? (previous.data ?? null) : null;

  /** Saves `serialized` as the document's next version; whether it was saved. */
  async function saveAs(target: DocumentSaver, serialized: string) {
    // The save belongs to the editing session it started in: a response that
    // comes after the panel closed or another file opened applies to nothing.
    const request = panel.beginSave();
    // Why it did not happen stays in the panel, beside the edits it is about.
    let failure: SaveFailure | null = null;
    try {
      const version = await target.save(serialized);
      request.apply(version, serialized);
      return true;
    } catch (error) {
      failure = { ...saveFailureKindOf(error), error, content: serialized };
      return false;
    } finally {
      request.finish(failure);
    }
  }

  async function saveEdits() {
    const current = file;
    if (!current || !saver || !panel.dirty || saving) return;
    const serialized = contents.get(current.id)?.getContent();
    if (serialized != null) await saveAs(saver, serialized);
  }

  // An older version is read, not edited; its text can be brought forward as
  // the newest version instead, as the reader's edit of the latest one.
  const restorer = latest ? saverOf(latest) : null;
  const restorable = !!restorer && whole && !draft;
  async function restoreVersion() {
    if (!restorer || !restorable || content?.kind !== "markdown" || saving) return;
    // The restored text is the text on show, so the panel looks the same
    // afterwards: the confirmation says what happened.
    const number = position + 1;
    if (await saveAs(restorer, content.text)) {
      toast.success(t("file_preview_version_restored", { number }));
    }
  }

  /** The reader drops their edits: on the Cancel button, or agreeing to in the dialog. */
  function discardEdits() {
    if (file) contents.get(file.id)?.resetEditor();
    if (panel.pendingDiscard) panel.pendingDiscard.proceed();
    else panel.dropEdits();
  }

  // A save that lands is said once; the status under the title is only seen,
  // so "Saving…" never chatters while the reader types. The notice of one that
  // failed is an alert.
  const saveState = panel.saveState;
  const lastSaveState = useRef(saveState);
  useEffect(() => {
    if (saveState === "saved" && lastSaveState.current === "saving") {
      announce(t("all_changes_saved"));
    }
    lastSaveState.current = saveState;
  }, [saveState, announce, t]);

  const failure = file ? panel.saveFailure : null;
  const saveNotice = (() => {
    if (!failure) return null;
    if (failure.kind === "content_too_long") {
      const slides = [...new Set(failure.problems.map((problem) => problem.slide))].sort(
        (a, b) => a - b
      );
      const first = failure.problems.find((problem) => problem.slide === slides[0])!;
      return {
        title: t("presentation_save_too_long_title", {
          count: slides.length,
          slides: new Intl.ListFormat(locale, { type: "conjunction" }).format(slides.map(String))
        }),
        // The usual way out, moving detail to the notes, is none for the notes.
        description: failure.problems.every((problem) => problem.slot === "notes")
          ? t("presentation_save_notes_too_long_description")
          : t("presentation_save_too_long_description"),
        action: {
          label: t("presentation_show_slide", { number: first.slide }),
          // To the field itself: that is where the text is shortened.
          run: () => file && contents.get(file.id)?.showSlide?.(first.slide, first.slot)
        }
      };
    }
    if (failure.kind === "newer_version")
      return {
        title: t("presentation_save_newer_version_title"),
        description: t("presentation_save_newer_version_description"),
        action: null
      };
    if (failure.kind === "unavailable")
      return {
        title: t("file_preview_save_unavailable_title"),
        description: t("file_preview_save_unavailable_description"),
        // Restoring an older version has its own button to press again.
        action: panel.dirty
          ? { label: t("retry"), run: () => void (autosaves ? panel.flush() : saveEdits()) }
          : null
      };
    return {
      title: t("file_preview_save_refused_title"),
      description: [
        getErrorMessage(failure.error, t),
        ...errorReferenceLines(failure.error, t)
      ].join(" · "),
      action: null
    };
  })();
  const namesImages =
    content?.kind === "markdown" && /!\[[^\]\n]*\]\(eneo-file:[0-9a-f]{32}/.test(content.text);

  async function saveOriginal() {
    if (!file) return;
    setDownloading(true);
    await downloadDocument(file, panel, t);
    setDownloading(false);
  }

  const views =
    file && content && panel.status === "ready"
      ? [
          { file, content, pending: false },
          ...(panel.replacementFile && panel.replacementContent
            ? [{ file: panel.replacementFile, content: panel.replacementContent, pending: true }]
            : [])
        ]
      : [];
  // What to mark in the file: a quote the user asked to see in place, else the
  // quote waiting in the composer, so it stays visible while the question is written.
  const highlight = panel.highlight ?? (panel.quote?.fileId === file?.id ? panel.quote : null);

  // Versions newest first, as the menu lists them: every version with who
  // made it and when, the current one marked.
  const versionRows = versions.map((version, index) => ({ version, number: index + 1 })).reverse();
  const versionMenu = (
    <DropdownMenu
      placement="below"
      alignment="start"
      menuWidth={288}
      hasChevron
      button={{
        label: `${position + 1} / ${versions.length}`,
        tooltip: t("file_preview_versions"),
        variant: "ghost",
        size: "sm",
        icon: <History className="size-4" />
      }}
    >
      {[
        ...versionRows.map((row) => (
          <DropdownMenuItem
            key={row.version.id}
            icon={
              row.version.id === file?.id ? (
                <Check className="size-4" />
              ) : (
                <span className="size-4" aria-hidden="true" />
              )
            }
            label={t("file_preview_version_number", { number: row.number })}
            description={
              <>
                {row.version.revises_file_id
                  ? t("file_preview_edited_by_you")
                  : t("file_preview_version_by_assistant")}
                {row.version.created_at && (
                  <>
                    {" · "}
                    <ClientTime value={row.version.created_at} format="date_time" />
                  </>
                )}
              </>
            }
            onClick={() => panel.open(row.version)}
          />
        ))
      ]}
    </DropdownMenu>
  );

  // The document row shows for a loaded file: its versions, its export, or
  // the save bar while edits are unsaved. A draft has none of these yet.
  const toolbar = !file ? undefined : panel.dirty && !autosaved ? (
    <div
      role="status"
      className="border-ax-border bg-ax-muted flex shrink-0 items-center justify-between gap-2 border-b py-1.5 ps-4 pe-3"
    >
      <span className="text-ax-text-secondary flex min-w-0 items-center gap-2 text-sm">
        <span aria-hidden="true" className="bg-ax-warning size-2 shrink-0 rounded-full" />
        <span className="truncate">{t("file_preview_unsaved_changes")}</span>
      </span>
      <span className="flex shrink-0 items-center gap-1">
        <Button
          label={t("cancel")}
          variant="ghost"
          size="sm"
          isDisabled={saving}
          onClick={discardEdits}
        />
        <Button
          label={saving ? t("file_preview_saving") : t("save")}
          variant="primary"
          size="sm"
          isLoading={saving}
          isInterruptible
          onClick={() => void saveEdits()}
        />
      </span>
    </div>
  ) : (
    <div className="border-ax-border flex shrink-0 items-center justify-between gap-2 border-b py-1.5 ps-3 pe-3">
      {/* What applies to the version on show stands beside its menu: the
          change marks for one with a version before it, and bringing an
          older one forward as the newest. */}
      <span className="flex min-w-0 items-center gap-1">
        {versions.length > 1 && versionMenu}
        {comparable && (
          <ToggleButton
            label={t("file_preview_show_changes")}
            tooltip={t("file_preview_show_changes")}
            icon={<Diff className="size-4" />}
            isIconOnly
            size="sm"
            isPressed={panel.showChanges}
            onPressedChange={(on) => panel.setShowChanges(on)}
          />
        )}
        {restorable && (
          <Button
            label={t("file_preview_restore")}
            tooltip={t("file_preview_restore_version")}
            variant="secondary"
            size="sm"
            icon={<RotateCcw className="size-4" />}
            isLoading={saving}
            isInterruptible
            onClick={() => void restoreVersion()}
          />
        )}
      </span>
      <span className="flex shrink-0 items-center gap-1">
        {exporting ? (
          <ExportMenu
            fileId={file.id}
            title={title}
            namesImages={namesImages}
            exporting={exporting}
            onSaveOriginal={() => void saveOriginal()}
            compact={narrow}
          />
        ) : (
          <IconButton
            label={t("generated_file_download", { name: file.name })}
            tooltip={t("download")}
            icon={<Download className="size-4" />}
            variant="ghost"
            size="sm"
            isLoading={downloading}
            onClick={() => void saveOriginal()}
          />
        )}
      </span>
    </div>
  );

  return (
    <PanelFrame
      icon={
        file ? (
          <FileKindIcon mimetype={file.mimetype} className="size-4" />
        ) : (
          <FileText className="size-4" />
        )
      }
      title={title}
      detail={detail}
      status={
        draft ? (
          <p className="text-ax-text-accent flex items-center gap-1.5 text-xs">
            <span aria-hidden="true" className="bg-ax-accent size-1.5 shrink-0 rounded-full" />
            {t("file_preview_writing")}
          </p>
        ) : editableSoon ? (
          <p className="text-ax-text-secondary truncate text-xs">
            {t("file_preview_editable_after_answer")}
          </p>
        ) : autosaves && panel.saveState ? (
          <p
            className={cn(
              "flex items-center gap-1.5 text-xs",
              panel.saveState === "failed" ? "text-ax-error" : "text-ax-text-secondary"
            )}
          >
            {t(
              panel.saveState === "failed"
                ? "file_preview_not_saved"
                : panel.saveState === "saving"
                  ? "file_preview_saving"
                  : "save_status_saved_short"
            )}
          </p>
        ) : latest ? (
          <p className="text-ax-text-secondary flex min-w-0 items-center gap-1.5 text-xs">
            <span className="truncate">
              {file?.revises_file_id
                ? t("file_preview_older_version_edited_by_you")
                : t("file_preview_older_version")}
            </span>
            <button
              type="button"
              className="text-ax-text-accent focus-visible:outline-ring rounded-ax-inner shrink-0 font-medium underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2"
              onClick={() => latest && panel.open(latest)}
            >
              {t("file_preview_show_latest")}
            </button>
          </p>
        ) : undefined
      }
      toolbar={toolbar}
      switcher={switcher}
      maximise={maximise}
      onClose={() => panel.close()}
    >
      {saveNotice && (
        <div className="border-ax-border shrink-0 border-b">
          <Banner
            role="alert"
            status="error"
            container="section"
            title={saveNotice.title}
            description={saveNotice.description}
            endContent={
              saveNotice.action && (
                <Button
                  label={saveNotice.action.label}
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    rescue(firstControl);
                    saveNotice.action?.run();
                  }}
                />
              )
            }
            isDismissable
            onDismiss={() => {
              rescue(firstControl);
              panel.dismissSaveFailure();
            }}
          />
        </div>
      )}
      {updating && (
        <div className="border-ax-border shrink-0 border-b px-4 py-2 text-sm">
          {panel.replacementError ? (
            <>
              <p>{t("file_preview_update_failed")}</p>
              <Button
                label={t("retry")}
                variant="secondary"
                size="sm"
                className="mt-2"
                onClick={() => panel.retry()}
              />
            </>
          ) : panel.dirty && panel.replacementContent ? (
            // The newer version waits until the reader is done with their edits.
            <>
              <p className="text-ax-text-secondary text-xs">
                {t("file_preview_newer_version_while_editing")}
              </p>
              <Button
                label={t("file_preview_show_latest")}
                variant="secondary"
                size="sm"
                className="mt-2"
                onClick={discardEdits}
              />
            </>
          ) : (
            <>
              <p className="text-ax-text-accent font-medium">
                {t("file_preview_updating", { name: nextTitle })}
              </p>
              <p className="text-ax-text-secondary text-xs">{t("file_preview_keep_current")}</p>
            </>
          )}
        </div>
      )}
      <div
        ref={body}
        className={cn(
          "relative flex min-h-0 flex-1 flex-col",
          // A notice above it in a short window leaves the slide room to be read.
          autosaved && "short:min-h-48"
        )}
      >
        {draft ? (
          <DraftPreview draft={draft} />
        ) : !file ? null : panel.status === "loading" ? (
          <p className="text-ax-text-secondary p-6 text-sm">{t("file_preview_loading")}</p>
        ) : panel.status === "too_large" ? (
          <p className="text-ax-text-secondary p-6 text-sm">{t("file_preview_too_large")}</p>
        ) : panel.status === "failed" || !content ? (
          <div className="flex flex-col items-start gap-3 p-6">
            <p className="text-ax-text-secondary text-sm">{t("file_preview_failed")}</p>
            <Button
              label={t("retry")}
              variant="secondary"
              size="sm"
              onClick={() => panel.retry()}
            />
          </div>
        ) : (
          views.map((view) => (
            <div
              key={panel.viewKey(view.file)}
              className={cn("absolute inset-0 flex min-h-0 flex-col", view.pending && "invisible")}
              inert={view.pending || undefined}
              aria-hidden={view.pending ? "true" : undefined}
            >
              <FilePreviewContent
                ref={(handle) => {
                  if (handle) contents.set(view.file.id, handle);
                  return () => {
                    contents.delete(view.file.id);
                  };
                }}
                content={view.content}
                initialSlide={
                  positionInDeck &&
                  versionsOf(view.file).some((v) => v.id === positionInDeck.fileId)
                    ? positionInDeck.slide
                    : undefined
                }
                onSlideChange={(slide) => setPositionInDeck({ fileId: view.file.id, slide })}
                title={view.file.name}
                // A presentation goes to a slide asked to be shown; the slide
                // of the waiting question is marked, never gone to by itself.
                highlight={
                  view.pending ? null : view.content.kind === "pptx" ? panel.highlight : highlight
                }
                slideContext={view.pending ? null : panel.quotedSlide}
                onAskSlide={
                  !view.pending && editable
                    ? (reference) => {
                        panel.quoteSlide(reference);
                        const place = panel.quotedPlace;
                        if (place) {
                          announce(
                            t("presentation_context_added", { place: slidePlaceLabel(place, t) })
                          );
                        }
                      }
                    : undefined
                }
                onAskSlideLayout={
                  !view.pending && editable
                    ? (slide, layout) => {
                        // The slide becomes what the question is about, and the
                        // request waits in the composer for the reader to send. It
                        // names the layout's id too: a template can hold several
                        // layouts of the same name, under different masters.
                        panel.quoteSlide({ slide, slot: null });
                        panel.suggestMessage(
                          t("presentation_layout_request", { name: layout.name, id: layout.id }),
                          true
                        );
                      }
                    : undefined
                }
                editable={!view.pending && editable}
                edits={view.pending ? null : panel.editsOf(view.file)}
                previousMarkdown={view.pending ? null : previousMarkdown}
                onReady={() => panel.finishReplacement(view.file.id)}
                onError={() => panel.failReplacement(view.file.id)}
                onQuote={(text, locator) => panel.quoteSelection(text, locator)}
                onChange={(text) => panel.setEdits(view.file.id, text)}
                onSave={() => void (autosaves ? panel.flush() : saveEdits())}
                behind={!view.pending && (panel.dirty || saving || panel.previewBehind)}
                saved={view.pending ? null : panel.savedContentOf(view.file)}
                rejected={
                  !view.pending && failure?.kind === "content_too_long"
                    ? { content: failure.content, problems: failure.problems }
                    : null
                }
              />
            </div>
          ))
        )}
      </div>
      <ConfirmDialogControlled
        open={panel.pendingDiscard !== null}
        onOpenChange={(open) => {
          if (!open) panel.keepEditing();
        }}
        title={t("file_preview_discard_edits_title")}
        description={t("file_preview_discard_edits_description")}
        confirmLabel={t("file_preview_discard_edits")}
        onConfirm={discardEdits}
      />
    </PanelFrame>
  );
}
