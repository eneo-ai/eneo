import { FieldStatus } from "@astryxdesign/core/FieldStatus";
import { useTranslations } from "use-intl";
import { ModelSelector } from "@/components/ai-elements/model-selector";
import { useAppContext } from "@/components/providers/app-context";
import { SettingsGroup, SettingsRow } from "@/components/composites/settings-rows";
import { useEditorField, useEditorChanges } from "@/features/spaces/resource-editor";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from "@/components/ui/select";
import { useSpace } from "@/features/spaces/use-space";
import { useModelDraft } from "@/features/assistants/editor/use-assistant-ai-draft";
import { ModelKwargsRows } from "@/features/assistants/editor/model-kwargs-rows";
import { takesAudio, type App } from "../apps";

export function AiSection({ app }: { app: App }) {
  const t = useTranslations();
  const { space } = useSpace();
  const { tenant } = useAppContext();

  const changes = useEditorChanges();
  const usesAudio = takesAudio(changes.input_fields ?? app.input_fields);

  const ai = useModelDraft(app, "app");
  const transcription = useEditorField({
    key: "transcription",
    value: app.transcription_model?.id ?? "",
    patch: (id) => ({ transcription_model: id ? { id } : null })
  });
  const canTranscribe = space.transcription_models.length > 0;
  // The app keeps a model that has left the space, but cannot use it.
  const transcriptionId = space.transcription_models.some(({ id }) => id === transcription.value)
    ? transcription.value
    : "";
  const { modelId, kwargs } = ai.value;
  const model = space.completion_models.find((candidate) => candidate.id === modelId) ?? null;

  return (
    <SettingsGroup title={t("ai_settings")}>
      {usesAudio && (
        <SettingsRow
          title={t("transcription_model")}
          description={t("transcription_model_description")}
          htmlFor={canTranscribe ? "app-transcription-model" : undefined}
        >
          {canTranscribe ? (
            <Select value={transcriptionId} onValueChange={transcription.setValue}>
              <SelectTrigger id="app-transcription-model" className="w-full">
                <SelectValue placeholder={t("select_a_model")} />
              </SelectTrigger>
              <SelectContent>
                {space.transcription_models.map((candidate) => (
                  <SelectItem key={candidate.id} value={candidate.id}>
                    {candidate.nickname ?? candidate.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : (
            <FieldStatus type="warning" variant="detached" message={t("eneo_error_9100")} />
          )}
        </SettingsRow>
      )}

      <SettingsRow
        title={t("completion_model")}
        description={t("this_model_will_be_used")}
        htmlFor="app-completion-model"
      >
        <ModelSelector
          id="app-completion-model"
          models={space.completion_models}
          selectedId={modelId}
          onSelect={(id) => ai.setValue({ modelId: id, kwargs })}
          className="w-full justify-between"
          showPricing={tenant.show_model_pricing}
        />
      </SettingsRow>

      <ModelKwargsRows
        showProblems
        idPrefix="app"
        model={model}
        kwargs={kwargs}
        behaviourDescription={t("select_preset_behavior")}
        onChange={(next) => ai.setValue({ modelId, kwargs: next })}
      />
    </SettingsGroup>
  );
}
