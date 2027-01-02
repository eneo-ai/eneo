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
  // A migrated model can stay on its app, but cannot be assigned to another.
  const transcriptionModels = space.transcription_models.filter(
    (model) =>
      model.usable_in_space &&
      (!model.migrated_to_model_id || model.id === app.transcription_model?.id)
  );
  const canTranscribe = transcriptionModels.length > 0;
  const transcriptionId = transcriptionModels.some(({ id }) => id === transcription.value)
    ? transcription.value
    : "";
  // An app without a model is given one when it is saved with its first audio input.
  const givenOnSave = !app.transcription_model && !takesAudio(app.input_fields);
  const transcriptionProblem = !canTranscribe
    ? t("app_transcription_model_none")
    : !transcriptionId && !givenOnSave
      ? t("app_transcription_model_choose")
      : null;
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
          {canTranscribe && (
            <Select value={transcriptionId} onValueChange={transcription.setValue}>
              <SelectTrigger
                id="app-transcription-model"
                aria-describedby={
                  transcriptionProblem ? "app-transcription-model-problem" : undefined
                }
                className="w-full"
              >
                <SelectValue placeholder={t("select_a_model")} />
              </SelectTrigger>
              <SelectContent>
                {transcriptionModels.map((candidate) => (
                  <SelectItem key={candidate.id} value={candidate.id}>
                    {candidate.nickname ?? candidate.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          {transcriptionProblem && (
            <FieldStatus
              id="app-transcription-model-problem"
              type="warning"
              variant="detached"
              message={transcriptionProblem}
            />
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
