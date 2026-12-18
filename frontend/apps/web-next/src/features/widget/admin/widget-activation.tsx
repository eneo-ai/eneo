import { useState } from "react";
import { useTranslations } from "use-intl";
import { WidgetAccessReview } from "./widget-access-review";
import { WidgetPublicationDialog } from "./widget-publication-dialog";
import type { Widget } from "./queries";
import type { WidgetOverviewItem } from "./org/queries";
import { toastWidgetError, widgetErrorCode, widgetErrorMessage } from "./errors";

// Show the start of the explanation even after reading to the end of a long
// review. Focus announces it without a second live announcement.
function focusChange(message: HTMLParagraphElement | null) {
  message?.focus({ preventScroll: true });
  message?.scrollIntoView({ block: "start" });
}

export function WidgetActivation({
  widget,
  confirm,
  close,
  latest,
  reload
}: {
  widget: Widget | WidgetOverviewItem;
  confirm: () => Promise<void>;
  close: () => void;
  latest: () => Promise<Widget | WidgetOverviewItem | null>;
  reload: () => Promise<void>;
}) {
  const t = useTranslations();
  const [changed, setChanged] = useState<string | null>(null);
  const [current, setCurrent] = useState<Widget | WidgetOverviewItem | null>(null);
  const [loading, setLoading] = useState(false);
  async function submit() {
    if (loading) return;
    setLoading(true);
    try {
      if (changed || !widget.access_review) await reload();
      else await confirm();
      close();
    } catch (error) {
      const code = widgetErrorCode(error);
      if (
        code === "widget_revision_conflict" ||
        code === "widget_policy_violation" ||
        code === "widget_serving_blocked"
      ) {
        setChanged(
          code === "widget_revision_conflict"
            ? t("widget_admin_review_changed")
            : (widgetErrorMessage(error, t) ?? t("widget_admin_review_changed"))
        );
        setCurrent(await latest().catch(() => null));
      } else {
        close();
        toastWidgetError(error, t);
      }
    } finally {
      setLoading(false);
    }
  }
  return (
    <WidgetPublicationDialog
      title={t("widget_admin_review_title", { name: widget.name })}
      description={t("widget_admin_visitor_access_description")}
      reviewLabel={t("widget_admin_review_access")}
      confirmLabel={
        changed || !widget.access_review
          ? t("widget_admin_review_reload")
          : t("widget_admin_review_confirm")
      }
      loading={loading}
      close={close}
      confirm={() => void submit()}
    >
      {changed && (
        <>
          <p
            ref={focusChange}
            tabIndex={-1}
            className="focus-visible:outline-ring bg-ax-orange-muted text-ax-orange scroll-mt-1 rounded-lg px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-2"
          >
            {changed}
          </p>
          {current && (
            <>
              <h3 className="font-medium">{t("widget_admin_review_current")}</h3>
              <WidgetAccessReview
                widget={current}
                heading="h4"
                previousBudget={widget.access_review?.daily_token_budget}
              />
            </>
          )}
          <details className="border-ax-border border-t pt-2">
            <summary className="focus-visible:outline-ring mb-2 cursor-pointer py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11">
              {t("widget_admin_review_previous")}
            </summary>
            <WidgetAccessReview widget={widget} />
          </details>
        </>
      )}
      {!changed && <WidgetAccessReview widget={widget} />}
    </WidgetPublicationDialog>
  );
}
