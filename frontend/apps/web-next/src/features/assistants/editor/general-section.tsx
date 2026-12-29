import { useTranslations } from "use-intl";
import { useEffect, useRef } from "react";
import { FieldProblem, fieldProblemProps } from "@/components/composites/field-problem";
import { useEditorField } from "@/features/spaces/resource-editor";
import { EditorIconField } from "@/features/spaces/editor-icon-field";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import type { Assistant } from "./use-assistant";

export function GeneralSection({
  assistant,
  focusName = false
}: {
  assistant: Assistant;
  /**
   * The editor opened right after the assistant was created with a default
   * name: focus the name field with that name selected, so typing replaces it.
   * Carries on the user's own action, like the name dialog it replaced.
   */
  focusName?: boolean;
}) {
  const t = useTranslations();
  const nameRef = useRef<HTMLInputElement>(null);

  const name = useEditorField({
    key: "assistant-name",
    value: assistant.name,
    clean: (value) => value.trim(),
    patch: (name) => ({ name }),
    problem: (value) => (value.trim() ? undefined : t("editor_name_required"))
  });
  const description = useEditorField({
    key: "assistant-description",
    value: assistant.description ?? "",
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
      <SettingsRow
        title={t("name")}
        description={t("assistant_name_description")}
        htmlFor="assistant-name"
      >
        <Input
          ref={nameRef}
          id="assistant-name"
          value={name.value}
          onChange={(event) => name.setValue(event.target.value)}
          {...fieldProblemProps("assistant-name", nameProblem)}
        />
        <FieldProblem id="assistant-name" problem={nameProblem} />
      </SettingsRow>
      <SettingsRow
        title={t("description")}
        description={t("assistant_description_description")}
        htmlFor="assistant-description"
      >
        <Textarea
          id="assistant-description"
          value={description.value}
          rows={4}
          placeholder={t("assistant_placeholder", { name: name.value })}
          onChange={(event) => description.setValue(event.target.value)}
        />
      </SettingsRow>
      <SettingsRow title={t("avatar")} description={t("avatar_description")}>
        <EditorIconField iconId={assistant.icon_id} />
      </SettingsRow>
    </SettingsGroup>
  );
}
