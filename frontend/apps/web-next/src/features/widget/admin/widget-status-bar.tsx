"use client";

import { isWidgetPaused } from "@eneo/eneo-js/widgets/publication";

import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { useTranslations } from "use-intl";
import { useId, useRef, useState } from "react";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { useFocusRescue } from "@/lib/focus-rescue";
import { toastApiError } from "@/lib/api/toast";
import type { AutosaveSnapshot, Widget, WidgetAutosave } from "./autosave";
import { blockerLabel } from "./blockers";
import { widgetApi } from "./queries";
import { WidgetActivation } from "./widget-activation";
import { widgetErrorMessage } from "./errors";

/**
 * Lifecycle of one widget: status, save state, why it cannot be activated
 * yet (or, once active, what keeps it from serving properly), and the
 * publication actions. Only admins can archive widgets.
 * Any editor can pause a widget.
 */
export function WidgetStatusBar({
  autosave,
  state,
  isAdmin,
  canPublish,
  onActivate,
  onPause,
  onArchive,
  onReload
}: {
  autosave: WidgetAutosave;
  state: AutosaveSnapshot<Widget>;
  isAdmin: boolean;
  canPublish: boolean;
  onActivate: (reviewed: Widget) => Promise<void>;
  onPause: () => Promise<void>;
  onArchive: () => Promise<void>;
  onReload: () => Promise<void>;
}) {
  const t = useTranslations();
  const ids = useId();
  const widget = state.widget;
  const blockers = widget.activation_blockers;
  const refusals = [...new Set(Object.values(state.refusals))];
  const canActivate = canPublish && !state.unsaved && blockers.length === 0;
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [busy, setBusy] = useState<"pause" | null>(null);
  const [review, setReview] = useState<Widget | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const rescueFocus = useFocusRescue();

  async function activate() {
    await autosave.flush();
    if (!review || !canPublish || autosave.unsaved || autosave.widget.activation_blockers.length)
      return;
    await onActivate(review);
    rescueFocus(heading.current);
  }

  async function pause() {
    if (busy) return;
    setBusy("pause");
    try {
      await onPause();
      rescueFocus(heading.current);
    } catch (error) {
      toastApiError(error, t);
    } finally {
      setBusy(null);
    }
  }
  async function archive() {
    if (archiving) return;
    setArchiving(true);
    try {
      await onArchive();
      setArchiveOpen(false);
    } catch (error) {
      toastApiError(error, t);
    } finally {
      setArchiving(false);
    }
  }

  const statusLabel =
    widget.status === "active"
      ? t("widget_admin_status_active")
      : widget.status === "paused_by_admin"
        ? t("widget_admin_status_paused_by_admin")
        : isWidgetPaused(widget.status)
          ? t("widget_admin_status_paused")
          : widget.status === "archived"
            ? t("widget_admin_status_archived")
            : t("widget_admin_status_draft");

  const saveLabel =
    state.status === "saving"
      ? t("widget_admin_saving")
      : state.status === "saved" && !state.unsaved
        ? t("widget_admin_saved")
        : state.status === "error"
          ? t("widget_admin_save_failed")
          : state.status === "refused"
            ? t("widget_admin_save_refused")
            : state.status === "conflict"
              ? // A lock published underneath the editor reads differently from
                // another person's edit; both end in a reload.
                (widgetErrorMessage(state.error, t) ?? t("widget_admin_save_conflict"))
              : "";

  const activateTooltip = !canPublish
    ? t("widget_admin_activate_admin_only")
    : blockers.length > 0
      ? t("widget_admin_activate_blocked")
      : null;
  // The tooltip never opens on touch, so the reason is also written out below.
  const adminOnlyNote =
    state.unsaved || canPublish || blockers.length > 0
      ? null
      : widget.status === "draft"
        ? t("widget_admin_ready_for_admin")
        : isWidgetPaused(widget.status)
          ? t("widget_admin_resume_admin_only")
          : null;
  const externalToolsNote =
    canPublish &&
    blockers.length === 0 &&
    (widget.status === "draft" || isWidgetPaused(widget.status))
      ? widget.access_review?.approval_required
        ? t("widget_admin_external_tools_note")
        : `${t("widget_admin_visitor_access_specialists")} ${t("widget_admin_external_tools_note")}`
      : null;
  const externalToolsNoteId = `${ids}-external-tools-note`;
  const activateLabel = isWidgetPaused(widget.status)
    ? t("widget_admin_resume")
    : t("widget_admin_activate");

  return (
    <section
      aria-labelledby="widget-status-title"
      className="bg-ax-card border-ax-border flex flex-col gap-3 rounded-xl border p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h2
            id="widget-status-title"
            ref={heading}
            tabIndex={-1}
            className="text-base font-semibold"
          >
            {t("widget_admin_status")}
          </h2>
          <Badge
            variant={
              widget.status === "active"
                ? "success"
                : isWidgetPaused(widget.status)
                  ? "warning"
                  : "neutral"
            }
            label={statusLabel}
          />
          {/* The header's save chip announces saved and failed; this is the
              editor's own, fuller wording next to the actions it affects. */}
          <span className="text-ax-text-secondary flex flex-wrap items-center gap-2 text-sm">
            {saveLabel}
            {state.status === "error" && (
              <Button
                variant="ghost"
                size="sm"
                label={t("widget_admin_retry_save")}
                onClick={() => void autosave.retry()}
              />
            )}
            {state.status === "conflict" && (
              <Button
                variant="ghost"
                size="sm"
                label={t("widget_admin_reload_discard")}
                isInterruptible
                clickAction={async () => {
                  try {
                    await onReload();
                  } catch (error) {
                    toastApiError(error, t);
                  }
                }}
              />
            )}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Keyed apart: a pressed Activate must not become the Pause button
              under the user's focus, nor Pause the Activate button. */}
          {widget.status === "active" ? (
            <Button
              key="pause"
              aria-describedby={isAdmin ? `${ids}-admin-pause-note` : undefined}
              label={t("widget_admin_pause")}
              isLoading={busy === "pause"}
              isInterruptible
              onClick={() => void pause()}
            />
          ) : widget.status !== "archived" ? (
            <Button
              key="activate"
              variant="primary"
              label={activateLabel}
              isDisabled={!canActivate}
              tooltip={activateTooltip ?? undefined}
              aria-describedby={
                blockers.length
                  ? "widget-status-blockers"
                  : state.unsaved
                    ? "widget-status-edits"
                    : adminOnlyNote
                      ? "widget-status-admin-only"
                      : externalToolsNote
                        ? externalToolsNoteId
                        : undefined
              }
              onClick={() => setReview(widget)}
            />
          ) : null}
          {isAdmin && widget.status !== "archived" && (
            <Button
              variant="destructive"
              label={t("widget_admin_archive")}
              onClick={() => setArchiveOpen(true)}
            />
          )}
        </div>
      </div>

      {refusals.length > 0 && (
        <div className="bg-ax-error-muted text-ax-red rounded-lg px-3 py-2 text-sm">
          <p className="font-medium">{t("widget_admin_refusals_title")}</p>
          <ul className="mt-1 list-disc pl-5">
            {refusals.map((message) => (
              <li key={message}>{message}</li>
            ))}
          </ul>
        </div>
      )}
      {isAdmin && widget.status === "active" && (
        <p id={`${ids}-admin-pause-note`} className="text-ax-text-secondary text-sm">
          {t("widget_admin_pause_restriction")}
        </p>
      )}
      {blockers.length > 0 ? (
        <div
          id="widget-status-blockers"
          className="bg-ax-warning-muted text-ax-text rounded-lg px-3 py-2 text-sm"
        >
          <p className="font-medium">
            {widget.status === "active"
              ? t("widget_admin_active_issues_title")
              : t("widget_admin_blockers_title")}
          </p>
          <ul className="mt-1 list-disc pl-5">
            {blockers.map((blocker) => (
              <li key={blocker}>{blockerLabel(blocker, t)}</li>
            ))}
          </ul>
        </div>
      ) : state.unsaved && (widget.status === "draft" || isWidgetPaused(widget.status)) ? (
        <p id="widget-status-edits" className="text-ax-text-secondary text-sm">
          {t("widget_admin_finish_edits")}
        </p>
      ) : adminOnlyNote ? (
        <p id="widget-status-admin-only" className="text-ax-text-secondary text-sm">
          {adminOnlyNote}
        </p>
      ) : externalToolsNote ? (
        <p id={externalToolsNoteId} className="text-ax-text-secondary text-sm">
          {externalToolsNote}
        </p>
      ) : null}

      {review && (
        <WidgetActivation
          widget={review}
          latest={() => widgetApi.get(review.id)}
          confirm={activate}
          close={() => setReview(null)}
          reload={onReload}
        />
      )}
      <ConfirmDialogControlled
        open={archiveOpen}
        onOpenChange={(open) => {
          if (!archiving) setArchiveOpen(open);
        }}
        title={t("widget_admin_archive_title")}
        description={t("widget_admin_archive_description")}
        confirmLabel={t("widget_admin_archive")}
        pending={archiving}
        onConfirm={() => void archive()}
      />
    </section>
  );
}
