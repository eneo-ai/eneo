import { useTranslations } from "use-intl";
import { ResourceAttachmentsSection } from "@/features/files/resource-attachments-section";
import type { App } from "../apps";

export function AttachmentsSection({ app }: { app: App }) {
  const t = useTranslations();

  return (
    <ResourceAttachmentsSection
      attachments={app.attachments ?? []}
      allowedAttachments={app.allowed_attachments}
      description={t("app_attachments_description")}
    />
  );
}
