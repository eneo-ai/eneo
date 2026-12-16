import { Button } from "@astryxdesign/core/Button";
import { Layout, LayoutFooter } from "@astryxdesign/core/Layout";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Dialog, DialogHeader } from "@/components/astryx/dialog";
import { useState } from "react";
import { useTranslations } from "use-intl";
import { WidgetAccessReview } from "./widget-access-review";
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
  function openChanged(open: boolean) {
    if (!open && !loading) close();
  }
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
    <Dialog
      isOpen
      onOpenChange={openChanged}
      purpose="form"
      width={540}
      maxHeight="calc(100dvh - 2rem)"
    >
      <Layout
        header={
          <DialogHeader
            title={t("widget_admin_review_title", { name: widget.name })}
            onOpenChange={openChanged}
          />
        }
        content={
          <ScrollableArea
            axis="block"
            role="region"
            label={t("widget_admin_review_access")}
            paddingInline={4}
            overscroll="contain"
            className="focus-visible:outline-ring focus-visible:outline-2 focus-visible:-outline-offset-2"
          >
            <div className="flex flex-col gap-3">
              <p className="text-ax-text-secondary text-sm">
                {t("widget_admin_visitor_access_description")}
              </p>
              {changed && (
                <>
                  <p
                    ref={focusChange}
                    tabIndex={-1}
                    className="focus-visible:outline-ring scroll-mt-1 focus-visible:outline-2 focus-visible:outline-offset-2"
                  >
                    {changed}
                  </p>
                  {current && (
                    <>
                      <h3 className="font-medium">{t("widget_admin_review_current")}</h3>
                      <WidgetAccessReview widget={current} />
                    </>
                  )}
                  <h3 className="font-medium">{t("widget_admin_review_previous")}</h3>
                </>
              )}
              <WidgetAccessReview widget={widget} />
            </div>
          </ScrollableArea>
        }
        footer={
          <LayoutFooter>
            <div className="flex flex-wrap justify-end gap-2">
              <Button label={t("cancel")} isDisabled={loading} onClick={close} />
              <Button
                variant="primary"
                label={
                  changed || !widget.access_review
                    ? t("widget_admin_review_reload")
                    : t("widget_admin_review_confirm")
                }
                isLoading={loading}
                isInterruptible
                onClick={() => void submit()}
              />
            </div>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
