import { useTranslations } from "use-intl";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useEditorField } from "@/features/spaces/resource-editor";
import { Input } from "@/components/ui/input";
import type { App, InputFieldType } from "../apps";
import { InputTypeSelect } from "./input-type-select";

type EditableField = { type: InputFieldType; description: string };

/**
 * Edits the app's input fields (description + type). Apps are created with a
 * single field; the run page renders one control per field.
 */
export function InputSection({ app }: { app: App }) {
  const t = useTranslations();

  const { value: fields, setValue } = useEditorField<EditableField[]>({
    key: "input",
    value: app.input_fields.map(({ type, description }) => ({
      type,
      description: description ?? ""
    })),
    equals: (a, b) => JSON.stringify(a) === JSON.stringify(b),
    patch: (next) => ({
      input_fields: next.map(({ type, description }) => ({
        type,
        description: description || null
      }))
    })
  });

  function patchField(index: number, patch: Partial<EditableField>) {
    setValue(
      fields.map((field, position) => (position === index ? { ...field, ...patch } : field))
    );
  }

  return (
    <SettingsGroup title={t("input")}>
      {fields.map((field, index) => (
        <div key={index} className="flex flex-col gap-8">
          <SettingsRow
            title={t("input_description")}
            description={t("input_description_description")}
            htmlFor={`app-input-${index}-description`}
          >
            <Input
              id={`app-input-${index}-description`}
              value={field.description}
              onChange={(event) => patchField(index, { description: event.target.value })}
            />
          </SettingsRow>
          <SettingsRow
            title={t("input_type")}
            description={t("input_type_description")}
            htmlFor={`app-input-${index}-type`}
          >
            <InputTypeSelect
              id={`app-input-${index}-type`}
              value={field.type}
              onChange={(type) => patchField(index, { type })}
            />
          </SettingsRow>
        </div>
      ))}
    </SettingsGroup>
  );
}
