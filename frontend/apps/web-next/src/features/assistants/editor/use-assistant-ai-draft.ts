import { useTranslations } from "use-intl";
import { useEditorField } from "@/features/spaces/resource-editor";
import { useSpace } from "@/features/spaces/use-space";
import { assistantToolModel } from "./effective-config";
import { modelKwargFieldId } from "./model-kwargs-rows";
import {
  filterSupportedKwargs,
  firstInvalidNumericKwarg,
  numericKwargRange,
  modelKwargLabel,
  type ModelKwargs
} from "./model-kwargs";
import type { Assistant } from "./use-assistant";

export function useModelDraft(
  resource: Pick<Assistant, "completion_model" | "completion_model_kwargs">,
  idPrefix: "assistant" | "app"
) {
  const t = useTranslations();
  const { space } = useSpace();
  return useEditorField<{ modelId: string; kwargs: ModelKwargs }>({
    key: "ai",
    value: {
      modelId: resource.completion_model?.id ?? "",
      kwargs: resource.completion_model_kwargs ?? {}
    },
    equals: (a, b) => JSON.stringify(a) === JSON.stringify(b),
    problem: ({ modelId, kwargs }) => {
      const model = space.completion_models.find((m) => m.id === modelId);
      const invalid = firstInvalidNumericKwarg(model, kwargs);
      if (!invalid) return;
      const { min, max, wholeNumber } = numericKwargRange(model, invalid);
      const message = t(
        wholeNumber ? "form_problem_whole_number_between" : "form_problem_number_between",
        { min, max }
      );
      return {
        id: modelKwargFieldId(idPrefix, invalid, kwargs),
        message: modelKwargLabel(invalid, t) + " – " + message
      };
    },
    patch: ({ modelId, kwargs }) => ({
      completion_model: modelId ? { id: modelId } : null,
      completion_model_kwargs: filterSupportedKwargs(
        kwargs,
        space.completion_models.find((m) => m.id === modelId) ?? null
      )
    })
  });
}

export function useAssistantAiDraft(assistant: Assistant) {
  const { space } = useSpace();
  const savedModelId = assistant.completion_model?.id ?? "";
  const ai = useModelDraft(assistant, "assistant");
  const { modelId, kwargs } = ai.value;
  const model = space.completion_models.find((candidate) => candidate.id === modelId) ?? null;
  const toolModel = assistantToolModel(space.completion_models, {
    ...assistant,
    completion_model: model ?? (modelId === savedModelId ? assistant.completion_model : null)
  });
  const effectiveModel =
    space.completion_models.find((candidate) => candidate.id === toolModel?.id) ?? null;
  const savedToolModel = assistantToolModel(space.completion_models, assistant);
  const confirmed = toolModel?.id === savedToolModel?.id;
  return {
    modelId,
    kwargs,
    model,
    toolModel,
    savedToolModel,
    effectiveModel,
    confirmed,
    changeModel: (id: string) => ai.setValue({ modelId: id, kwargs }),
    changeKwargs: (next: ModelKwargs) => ai.setValue({ modelId, kwargs: next })
  };
}

export type AssistantAiDraft = ReturnType<typeof useAssistantAiDraft>;
