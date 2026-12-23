import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useLocale, useTranslations } from "use-intl";
import { useState } from "react";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useEditorField } from "@/features/spaces/resource-editor";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { browserApi } from "@/lib/api/browser";
import { unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { useSpace } from "@/features/spaces/use-space";
import { PublishDialog } from "../publish-dialog";
import { specialistNotices, specialistSpace } from "../specialist-publication";
import type { Assistant } from "./use-assistant";
import { invalidateExpiringApiKeys } from "@/features/api-keys/api-keys";

type PublishingAssistant = Pick<
  Assistant,
  "id" | "name" | "published" | "permissions" | "insight_enabled"
>;

function PublishStatusRow({ assistant }: { assistant: PublishingAssistant }) {
  const t = useTranslations();
  const locale = useLocale();
  const { space, routeId } = useSpace();
  const queryClient = useQueryClient();
  const [showDialog, setShowDialog] = useState(false);
  const published = assistant.published ?? false;

  const publish = useMutation({
    mutationFn: () =>
      unwrap(
        browserApi.POST("/api/v1/assistants/{id}/publish/", {
          params: { path: { id: assistant.id }, query: { published: !published } }
        })
      ),
    onSuccess: (updated) => {
      queryClient.setQueryData(["assistants", assistant.id], updated);
      void queryClient.invalidateQueries({ queryKey: ["spaces", routeId] });
      void invalidateExpiringApiKeys(queryClient);
      setShowDialog(false);
    },
    onError: (error) => toastApiError(error, t)
  });

  return (
    <SettingsRow title={t("status")} description={t("publishing_description")}>
      <div className="flex items-center gap-3">
        <Badge variant={published ? "default" : "outline"}>
          {published ? t("published") : t("draft")}
        </Badge>
        <Button
          variant={published ? "destructive" : "default"}
          size="sm"
          onClick={() => setShowDialog(true)}
        >
          {published ? t("unpublish") : t("publish")}
        </Button>
      </div>
      <PublishDialog
        open={showDialog}
        onOpenChange={setShowDialog}
        name={assistant.name}
        assistantId={assistant.id}
        published={published}
        pending={publish.isPending}
        publishHint={t("api_keys_notifications_publish_assistant_hint")}
        notices={
          showDialog
            ? specialistNotices(
                assistant,
                published ? "unpublish" : "publish",
                specialistSpace(space),
                t,
                locale
              )
            : undefined
        }
        onConfirm={() => publish.mutate()}
      />
    </SettingsRow>
  );
}

export function PublishingSection({ assistant }: { assistant: PublishingAssistant }) {
  const t = useTranslations();

  const permissions = assistant.permissions ?? [];
  const canPublish = permissions.includes("publish");
  const canToggleInsights = permissions.includes("insight_toggle");
  const insights = useEditorField({
    key: "insights",
    value: assistant.insight_enabled,
    patch: (insight_enabled) => ({ insight_enabled }),
    problem: () => (canToggleInsights ? undefined : t("only_space_admins_toggle"))
  });
  if (!canPublish && !canToggleInsights) return null;

  return (
    <SettingsGroup title={t("publishing")}>
      {canPublish && <PublishStatusRow assistant={assistant} />}
      <SettingsRow
        title={t("insights")}
        description={
          // Why the switch is off is written out: a title attribute is not shown on touch.
          canToggleInsights
            ? t("insights_description")
            : `${t("insights_description")} ${t("only_space_admins_toggle")}`
        }
      >
        <Label className="flex items-center justify-between gap-2 py-1 font-normal">
          {t("enable_insights")}
          <Switch
            checked={insights.value}
            disabled={!canToggleInsights}
            onCheckedChange={insights.setValue}
          />
        </Label>
      </SettingsRow>
    </SettingsGroup>
  );
}
