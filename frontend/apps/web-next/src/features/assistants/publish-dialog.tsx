import { useTranslations } from "use-intl";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";

import { useQuery } from "@tanstack/react-query";
import { browserApi } from "@/lib/api/browser";
import { assistantWidgetStatusQueryOptions } from "@/features/widget/admin/queries";

function WidgetPublicationNotice({
  assistantId,
  published
}: {
  assistantId: string;
  published: boolean;
}) {
  const t = useTranslations();
  const status = useQuery({
    ...assistantWidgetStatusQueryOptions(browserApi, assistantId),
    refetchOnMount: "always"
  });
  if (
    status.isFetching ||
    status.isError ||
    status.data?.widget_exposure === "unknown" ||
    status.data?.widget_exposure === "unavailable"
  ) {
    return (
      <p>
        {t(
          published ? "widget_assistant_unpublish_warning" : "widget_specialist_publish_conditional"
        )}
      </p>
    );
  }
  return status.data?.serves_active_widget || status.data?.exposed_on_publication ? (
    <p>
      {t(published ? "widget_assistant_unpublish_warning" : "widget_specialist_publish_notice")}
    </p>
  ) : null;
}

/**
 * Publish/unpublish confirmation shared by assistants, group chats and apps.
 * Ported from the Svelte PublishingDialog.
 */
export function PublishDialog({
  open,
  onOpenChange,
  name,
  published,
  pending,
  publishHint,
  assistantId,
  notices,
  onConfirm
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  name: string;
  published: boolean;
  pending: boolean;
  /** Extra hint shown below the description when publishing (not unpublishing). */
  publishHint?: string;
  assistantId?: string;
  notices?: readonly string[];
  onConfirm: () => void;
}) {
  const t = useTranslations();
  const action = published ? t("unpublish") : t("publish");
  return (
    <ConfirmDialogControlled
      open={open}
      onOpenChange={onOpenChange}
      title={`${action} ${name}`}
      description={
        published
          ? t("do_you_really_want_to_unpublish", { name })
          : t("do_you_want_to_publish", { name })
      }
      confirmLabel={pending ? t("loading") : action}
      variant={published ? "destructive" : "default"}
      pending={pending}
      notices={notices}
      onConfirm={onConfirm}
    >
      {open && assistantId && (
        <WidgetPublicationNotice assistantId={assistantId} published={published} />
      )}
      {!published && publishHint && <p className="text-muted-foreground text-xs">{publishHint}</p>}
    </ConfirmDialogControlled>
  );
}
