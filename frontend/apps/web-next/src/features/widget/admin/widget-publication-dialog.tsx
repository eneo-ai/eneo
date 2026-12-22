import { Button } from "@astryxdesign/core/Button";
import { Layout, LayoutFooter } from "@astryxdesign/core/Layout";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Dialog, DialogHeader } from "@/components/astryx/dialog";
import type { ReactNode } from "react";
import { useTranslations } from "use-intl";

type Props = {
  title: string;
  description: string;
  reviewLabel: string;
  confirmLabel: string;
  loading: boolean;
  close: () => void;
  confirm: () => void;
  children: ReactNode;
};

// Mount only while a review is open so the trigger can regain focus on dismissal.
export function WidgetPublicationDialog({
  title,
  description,
  reviewLabel,
  confirmLabel,
  loading,
  close,
  confirm,
  children
}: Props) {
  const t = useTranslations();
  function openChanged(open: boolean) {
    if (!open && !loading) close();
  }
  return (
    <Dialog
      isOpen
      onOpenChange={openChanged}
      purpose="form"
      width={660}
      maxHeight="calc(100dvh - 2rem)"
    >
      {/* Scroll the title and actions too. At high zoom they can fill the viewport.
          Keep native scrolling available even on the first frame after expanding a review. */}
      <ScrollableArea
        axis="block"
        minHeight={0}
        stickyContainment="always"
        role="region"
        label={reviewLabel}
        overscroll="contain"
        className="focus-visible:outline-ring focus-visible:outline-2 focus-visible:-outline-offset-2"
      >
        <Layout
          height="auto"
          header={<DialogHeader title={title} onOpenChange={openChanged} />}
          content={
            <div className="flex min-w-0 flex-col gap-3 px-4">
              <p className="text-ax-text-secondary text-sm">{description}</p>
              {children}
            </div>
          }
          footer={
            <LayoutFooter>
              <div className="flex flex-wrap justify-end gap-2">
                <Button label={t("cancel")} isDisabled={loading} onClick={close} />
                <Button
                  variant="primary"
                  label={confirmLabel}
                  isLoading={loading}
                  isInterruptible
                  onClick={confirm}
                />
              </div>
            </LayoutFooter>
          }
        />
      </ScrollableArea>
    </Dialog>
  );
}
