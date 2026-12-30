import { useTranslations } from "use-intl";
import { useId, useState } from "react";
import { FieldProblem, fieldProblemProps } from "@/components/composites/field-problem";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useEditorField } from "@/features/spaces/resource-editor";
import { Input } from "@/components/ui/input";
import { cleanRetentionDays, parseRetentionDays } from "@/features/spaces/retention-days";
import { useSpace } from "@/features/spaces/use-space";
import type { App } from "../apps";

/** Conversation retention; empty inherits the space policy. */
export function SecuritySection({ app }: { app: App }) {
  const t = useTranslations();
  const { space, can } = useSpace();
  const canEditRetention = space.personal || can("edit", "space");
  const readOnlyHintId = useId();
  const [daysVisited, setDaysVisited] = useState(false);

  const days = useEditorField({
    key: "app-retention-days",
    value: app.data_retention_days?.toString() ?? "",
    clean: cleanRetentionDays,
    patch: (value) => ({ data_retention_days: parseRetentionDays(value) }),
    problem: (value) =>
      !canEditRetention
        ? t("conversation_retention_space_admin_only")
        : parseRetentionDays(value) === undefined
          ? t("conversation_retention_invalid")
          : undefined
  });
  const daysProblem =
    daysVisited && parseRetentionDays(days.value) === undefined
      ? t("conversation_retention_invalid")
      : null;

  const inherited = space.data_retention_days ? `${space.data_retention_days} ${t("days")}` : "∞";

  return (
    <SettingsGroup title={t("security_and_privacy")}>
      <SettingsRow
        title={t("conversation_retention_title")}
        description={t("conversation_retention_app_description")}
        htmlFor="app-retention-days"
      >
        <div className="flex items-center gap-2">
          <Input
            id="app-retention-days"
            // Text, not number: a number input reports a half-typed "1e" as
            // empty, which would save as "inherit".
            type="text"
            inputMode="numeric"
            className="w-32"
            value={days.value}
            placeholder={inherited}
            onChange={(event) => days.setValue(event.target.value)}
            onBlur={() => {
              setDaysVisited(true);
            }}
            disabled={!canEditRetention}
            {...fieldProblemProps(
              "app-retention-days",
              daysProblem,
              canEditRetention ? undefined : readOnlyHintId
            )}
          />
          <span className="text-muted-foreground text-sm">{t("days")}</span>
        </div>
        <FieldProblem id="app-retention-days" problem={daysProblem} />
        {!canEditRetention && (
          <p id={readOnlyHintId} className="text-muted-foreground text-sm">
            {t("conversation_retention_space_admin_only")}
          </p>
        )}
      </SettingsRow>
    </SettingsGroup>
  );
}
