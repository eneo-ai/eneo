import { useTranslations } from "use-intl";
import { useEffect, useRef } from "react";
import { FieldProblem, fieldProblemProps } from "@/components/composites/field-problem";
import { useEditorField } from "@/features/spaces/resource-editor";
import { EditorIconField } from "@/features/spaces/editor-icon-field";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { App } from "../apps";

export function GeneralSection({
  app,
  focusName = false
}: {
  app: App;
  /**
   * The editor opened right after the app was created with a default name:
   * focus the name field with that name selected, so typing replaces it.
   * Carries on the user's own action, like the name dialog it replaced.
   */
  focusName?: boolean;
}) {
  const t = useTranslations();
  const nameRef = useRef<HTMLInputElement>(null);

  const name = useEditorField({
    key: "app-name",
    value: app.name,
    clean: (value) => value.trim(),
    patch: (name) => ({ name }),
    problem: (value) => (value.trim() ? undefined : t("editor_name_required"))
  });
  const description = useEditorField({
    key: "app-description",
    value: app.description ?? "",
    patch: (description) => ({ description })
  });

  const nameProblem = name.value.trim() ? null : t("editor_name_required");
  useEffect(() => {
    if (!focusName) return;
    nameRef.current?.focus();
    nameRef.current?.select();
  }, [focusName]);

  return (
    <SettingsGroup title={t("general")}>
      <SettingsRow title={t("name")} description={t("app_name_description")} htmlFor="app-name">
        <Input
          ref={nameRef}
          id="app-name"
          value={name.value}
          onChange={(event) => name.setValue(event.target.value)}
          {...fieldProblemProps("app-name", nameProblem)}
        />
        <FieldProblem id="app-name" problem={nameProblem} />
      </SettingsRow>
      <SettingsRow
        title={t("description")}
        description={t("app_description_description")}
        htmlFor="app-description"
      >
        <Textarea
          id="app-description"
          value={description.value}
          rows={4}
          onChange={(event) => description.setValue(event.target.value)}
        />
      </SettingsRow>
      <SettingsRow title={t("avatar")} description={t("avatar_description")}>
        <EditorIconField iconId={app.icon_id} />
      </SettingsRow>
    </SettingsGroup>
  );
}
