import { AlertCircle, CheckCircle2 } from "lucide-react";
import { useTranslations } from "use-intl";
import { useRef, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import { PAGE_COLUMN } from "@/components/composites/page-frame";
import { ListError } from "@/components/composites/query-state";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const neverChanges = () => () => {};

/** The app shell's page panel, which pages scroll in; null where no shell is mounted. */
function usePagePanel(): HTMLElement | null {
  return useSyncExternalStore(neverChanges, () => document.getElementById("main-content"));
}

/**
 * The governance page's unsaved changes and their Save. Save is never
 * disabled: while a section's problem blocks it, pressing it moves focus to
 * the first such problem (marked data-save-problem), or to this bar's status.
 */
export function PolicySaveBar({
  dirty,
  saveError,
  canSave,
  saving,
  onDiscard,
  onSave
}: {
  dirty: boolean;
  /** The failed save, shown with `ListError`; null when the last save did not fail. */
  saveError: unknown;
  canSave: boolean;
  saving: boolean;
  onDiscard: () => void;
  onSave: () => void;
}) {
  const t = useTranslations();
  const statusRef = useRef<HTMLSpanElement>(null);
  const panel = usePagePanel();
  if (!dirty && saveError == null) return null;

  function save() {
    if (saving) return;
    if (!canSave) {
      const problem = document.querySelector<HTMLElement>("[data-save-problem]");
      (problem ?? statusRef.current)?.focus();
      return;
    }
    onSave();
  }

  const row = (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="flex min-w-0 flex-1 items-center gap-2 text-sm">
        {saveError != null ? (
          <ListError error={saveError} title={t("governance_save_error")} compact />
        ) : !canSave ? (
          <>
            <AlertCircle className="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
            <span ref={statusRef} tabIndex={-1} className="text-muted-foreground">
              {t("governance_fix_validation")}
            </span>
          </>
        ) : (
          <>
            <CheckCircle2 className="text-primary size-4 shrink-0" aria-hidden="true" />
            <span className="text-muted-foreground">{t("governance_unsaved_changes")}</span>
          </>
        )}
      </div>
      <div className="flex items-center gap-2">
        <Button variant="ghost" onClick={onDiscard} disabled={saving}>
          {t("reset")}
        </Button>
        <Button onClick={save} aria-busy={saving}>
          {saving ? t("governance_saving") : t("governance_save_changes")}
        </Button>
      </div>
    </div>
  );
  const bar = (
    <div
      // Sticks to the bottom of the page panel, across its whole width, as
      // the panel's last child: it sits above the home indicator and the
      // panel scrolls clear of it (a fixed bar was offset for a sidebar that
      // phones and iPads held upright do not have). What it says and its
      // buttons keep to the page's own column (PageFrame's inset and column,
      // then the page's max-w-4xl), in line with the content.
      className={cn(
        "bg-background sticky bottom-0 z-10 border-t pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom,0px))] shadow-lg",
        panel && "wide:px-6 px-4"
      )}
      role="region"
      aria-label={t("governance_unsaved_changes_aria")}
    >
      {panel ? (
        <div className={PAGE_COLUMN}>
          <div className="max-w-4xl">{row}</div>
        </div>
      ) : (
        row
      )}
    </div>
  );
  // Without a shell (a test of the bar alone) it stays where the page has it.
  return panel ? createPortal(bar, panel) : bar;
}
