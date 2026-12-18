import { describe, expect, it, vi } from "vitest";

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy({}, { get: (_target, key) => () => String(key) })
}));

import type { CompletionModel, ImageModel, RerankModel } from "@eneo/eneo-js";
import {
  applyCatalogModelToDraft,
  changeDraftName,
  createEmptyDraft,
  draftToWizardModel,
  findDraftCostOverflow,
  hasDraftChanges,
  isDraftComplete,
  lookedUpReasoningLevels,
  modelToDraft,
  reasoningLevelsPatch
} from "./draft";

const imageModel = {
  id: "im-1",
  name: "gpt-image-1",
  nickname: "GPT Image",
  family: "openai",
  hosting: "usa",
  is_deprecated: false,
  description: null,
  cost_per_image: "0.04",
  default_size: "1536x1024",
  default_quality: "high",
  security_classification: null
} as unknown as ImageModel;

describe("image model drafts", () => {
  it("starts with auto defaults and no cost", () => {
    const draft = createEmptyDraft("image", "openai");

    expect(draft.defaultSize).toBe("auto");
    expect(draft.defaultQuality).toBe("auto");
    expect(draft.costPerImageStr).toBe("");
  });

  it("maps an existing image model into the form", () => {
    const draft = modelToDraft(imageModel, "image");

    expect(draft.name).toBe("gpt-image-1");
    expect(draft.displayName).toBe("GPT Image");
    expect(draft.costPerImageStr).toBe("0.04");
    expect(draft.defaultSize).toBe("1536x1024");
    expect(draft.defaultQuality).toBe("high");
    expect(draft.costPerMinuteStr).toBe("");
  });

  it("falls back to auto for a size or quality outside the vocabulary", () => {
    const draft = modelToDraft(
      { ...imageModel, default_size: "9x9", default_quality: "ultra" } as unknown as ImageModel,
      "image"
    );

    expect(draft.defaultSize).toBe("auto");
    expect(draft.defaultQuality).toBe("auto");
  });

  it("converts the draft into the wizard payload", () => {
    const draft = modelToDraft(imageModel, "image");

    const wizard = draftToWizardModel(draft);

    expect(wizard.costPerImage).toBe(0.04);
    expect(wizard.defaultSize).toBe("1536x1024");
    expect(wizard.defaultQuality).toBe("high");
    expect(wizard.costPerMinute).toBeNull();
  });

  it("takes the per-image price from a catalog entry and leaves token costs alone", () => {
    const draft = createEmptyDraft("image", "openai");

    const next = applyCatalogModelToDraft(
      draft,
      { name: "imagen-4.0-generate-001", cost_per_image: 0.04, input_cost_per_token: 1 },
      "image"
    );

    expect(next.name).toBe("imagen-4.0-generate-001");
    expect(next.costPerImageStr).toBe("0.04");
    expect(next.inputCostPerTokenStr).toBe("");
  });

  it("reports an oversized per-image price", () => {
    const draft = { ...createEmptyDraft("image", "openai"), costPerImageStr: "1e20" };

    expect(findDraftCostOverflow(draft)).toBe("perImage");
  });

  it("only needs a name and display name to be complete", () => {
    const draft = { ...createEmptyDraft("image", "openai"), name: "x", displayName: "X" };

    expect(isDraftComplete(draft, "image")).toBe(true);
    expect(isDraftComplete({ ...draft, displayName: "" }, "image")).toBe(false);
  });
});

describe("rerank model drafts", () => {
  it("only needs a name and display name to be complete", () => {
    const draft = {
      ...createEmptyDraft("rerank", "hosted_vllm"),
      name: "Qwen/Qwen3-Reranker-4B",
      displayName: "Qwen3 Reranker 4B"
    };

    expect(isDraftComplete(draft, "rerank")).toBe(true);
    expect(isDraftComplete({ ...draft, name: "" }, "rerank")).toBe(false);
  });

  it("takes the name from a catalog entry and leaves every cost empty", () => {
    const draft = applyCatalogModelToDraft(
      createEmptyDraft("rerank", "cohere"),
      { name: "rerank-v3.5", display_name: "Rerank 3.5", input_cost_per_token: 0.000002 },
      "rerank"
    );

    expect(draft.name).toBe("rerank-v3.5");
    expect(draft.displayName).toBe("Rerank 3.5");
    expect(draft.inputCostPerTokenStr).toBe("");
    expect(draftToWizardModel(draft)).toMatchObject({
      name: "rerank-v3.5",
      displayName: "Rerank 3.5",
      inputCostPerToken: null,
      outputCostPerToken: null
    });
  });

  it("starts with the default candidate factor and cap and sends them", () => {
    const draft = { ...createEmptyDraft("rerank", "cohere"), name: "r", displayName: "R" };

    expect([draft.candidateFactorStr, draft.maxCandidatesStr]).toEqual(["5", "100"]);
    expect(draftToWizardModel(draft)).toMatchObject({ candidateFactor: 5, maxCandidates: 100 });
  });

  it("reads the candidate factor and cap of an existing model", () => {
    const model = {
      id: "r-1",
      name: "rerank-v3.5",
      nickname: "Rerank",
      hosting: "eu",
      description: null,
      security_classification: null,
      candidate_factor: 3,
      max_candidates: 250
    } as unknown as RerankModel;

    const draft = modelToDraft(model, "rerank");

    expect([draft.candidateFactorStr, draft.maxCandidatesStr]).toEqual(["3", "250"]);
  });

  it.each([
    ["candidateFactorStr", "0"],
    ["candidateFactorStr", "21"],
    ["candidateFactorStr", ""],
    ["maxCandidatesStr", "0"],
    ["maxCandidatesStr", "1001"],
    ["maxCandidatesStr", "2.5"]
  ])("is incomplete when %s is %s", (field, value) => {
    const draft = {
      ...createEmptyDraft("rerank", "cohere"),
      name: "r",
      displayName: "R",
      [field]: value
    };

    expect(isDraftComplete(draft, "rerank")).toBe(false);
  });

  it("accepts the numbers a number input binds", () => {
    const draft = {
      ...createEmptyDraft("rerank", "cohere"),
      name: "r",
      displayName: "R",
      candidateFactorStr: 4 as unknown as string,
      maxCandidatesStr: 200 as unknown as string
    };

    expect(isDraftComplete(draft, "rerank")).toBe(true);
    expect(draftToWizardModel(draft)).toMatchObject({ candidateFactor: 4, maxCandidates: 200 });
  });
});

describe("reasoning levels", () => {
  function completion(reasoningEffort: object | null, reasoning = true): CompletionModel {
    return {
      id: "c1",
      name: "google/gemma-4-31B-it",
      nickname: "Gemma 4",
      hosting: "swe",
      description: null,
      max_input_tokens: 128000,
      max_output_tokens: 8192,
      vision: false,
      reasoning,
      supports_tool_calling: true,
      security_classification: null,
      supported_model_kwargs: reasoningEffort ? { reasoning_effort: reasoningEffort } : {}
    } as unknown as CompletionModel;
  }

  it("leaves discovered levels to Eneo, ticked for when they are taken over", () => {
    const draft = modelToDraft(
      completion({ supported: true, control: "select", options: ["high", "low", "medium"] }),
      "completion"
    );

    expect(draft.ownReasoningLevels).toBe(false);
    expect(draft.reasoningLevels).toEqual(["low", "medium", "high"]);
    expect(draft.knownReasoningLevels).toEqual(["low", "medium", "high"]);
    expect(draft.storedReasoningLevels).toEqual({
      levels: ["low", "medium", "high"],
      isOwn: false
    });
    expect(reasoningLevelsPatch(draft)).toEqual({});
  });

  it("says nothing of levels set by hand that the draft leaves as they were", () => {
    const own = modelToDraft(
      completion({ supported: true, control: "select", options: ["none", "high"], manual: true }),
      "completion"
    );
    expect(own.ownReasoningLevels).toBe(true);
    expect(own.reasoningLevels).toEqual(["none", "high"]);
    // Levels set by hand are not what Eneo finds for the model.
    expect(own.knownReasoningLevels).toEqual([]);
    expect(reasoningLevelsPatch(own)).toEqual({});

    const none = modelToDraft(
      completion({ supported: false, options: [], manual: true }),
      "completion"
    );
    expect(none.ownReasoningLevels).toBe(true);
    expect(reasoningLevelsPatch(none)).toEqual({});
  });

  it("sends levels set by hand once they are changed, an empty list too", () => {
    const own = modelToDraft(
      completion({ supported: true, control: "select", options: ["none", "high"], manual: true }),
      "completion"
    );

    expect(reasoningLevelsPatch({ ...own, reasoningLevels: ["high"] })).toEqual({
      reasoning_effort_options: ["high"]
    });
    expect(reasoningLevelsPatch({ ...own, reasoningLevels: [] })).toEqual({
      reasoning_effort_options: []
    });
  });

  it("sends Eneo's levels when they are taken over as they are", () => {
    const draft = modelToDraft(
      completion({ supported: true, control: "select", options: ["low", "medium", "high"] }),
      "completion"
    );

    expect(reasoningLevelsPatch({ ...draft, ownReasoningLevels: true })).toEqual({
      reasoning_effort_options: ["low", "medium", "high"]
    });
  });

  it("gives levels back to Eneo with null, and says nothing for a model that does not reason", () => {
    const draft = modelToDraft(
      completion({ supported: true, control: "select", options: ["none"], manual: true }),
      "completion"
    );

    expect(reasoningLevelsPatch({ ...draft, ownReasoningLevels: false })).toEqual({
      reasoning_effort_options: null
    });
    expect(reasoningLevelsPatch({ ...draft, reasoning: false })).toEqual({});
  });

  it("starts a model without levels known with no level ticked", () => {
    const saved = modelToDraft(completion(null, false), "completion");
    expect(saved.reasoningLevels).toEqual([]);
    expect(saved.knownReasoningLevels).toEqual([]);
    expect(saved.storedReasoningLevels).toEqual({ levels: [], isOwn: false });

    const added = createEmptyDraft("completion", "hosted_vllm");
    expect(added.reasoningLevels).toEqual([]);
    expect(reasoningLevelsPatch({ ...added, reasoning: true, ownReasoningLevels: true })).toEqual({
      reasoning_effort_options: []
    });
  });

  it("ticks the levels the registry lists for a picked model, in effort order", () => {
    const draft = applyCatalogModelToDraft(
      {
        ...createEmptyDraft("completion", "openai"),
        ownReasoningLevels: true,
        reasoningLevels: ["max"]
      },
      {
        name: "gpt-5.2",
        supports_reasoning: true,
        reasoning_effort_options: ["xhigh", "none", "low", "medium", "high", "later-word"]
      },
      "completion"
    );

    expect(draft.reasoning).toBe(true);
    expect(draft.ownReasoningLevels).toBe(false);
    expect(draft.reasoningLevels).toEqual(["none", "low", "medium", "high", "xhigh"]);
    expect(draft.knownReasoningLevels).toEqual(["none", "low", "medium", "high", "xhigh"]);
    expect(draftToWizardModel(draft).reasoningEffortOptions).toBeUndefined();
    expect(
      draftToWizardModel({ ...draft, ownReasoningLevels: true }).reasoningEffortOptions
    ).toEqual(["none", "low", "medium", "high", "xhigh"]);
  });

  it("leaves the boxes empty for a picked model the registry lists no levels of", () => {
    const draft = applyCatalogModelToDraft(
      { ...createEmptyDraft("completion", "hosted_vllm"), reasoningLevels: ["low"] },
      { name: "google/gemma-4-31B-it" },
      "completion"
    );

    expect(lookedUpReasoningLevels(undefined).reasoningLevels).toEqual([]);
    expect(draft.reasoningLevels).toEqual([]);
    expect(draft.knownReasoningLevels).toEqual([]);
  });

  it("creates a model with levels only when they are set by hand", () => {
    const draft = { ...createEmptyDraft("completion", "hosted_vllm"), reasoning: true };

    expect(draftToWizardModel(draft).reasoningEffortOptions).toBeUndefined();
    expect(
      draftToWizardModel({ ...draft, ownReasoningLevels: true, reasoningLevels: ["none", "high"] })
        .reasoningEffortOptions
    ).toEqual(["none", "high"]);
    expect(
      draftToWizardModel({ ...draft, reasoning: false, ownReasoningLevels: true })
        .reasoningEffortOptions
    ).toBeUndefined();
  });
});

it.each(["completion", "embedding", "transcription", "image", "rerank"] as const)(
  "distinguishes an empty %s row from a partial draft",
  (kind) => {
    const empty = createEmptyDraft(kind, "hosted_vllm");
    expect(hasDraftChanges(empty, kind, "hosted_vllm")).toBe(false);
    expect(hasDraftChanges({ ...empty, description: "Notes" }, kind, "hosted_vllm")).toBe(true);
  }
);

describe("leaving a catalog model for a manually entered ID", () => {
  const suggested = applyCatalogModelToDraft(
    createEmptyDraft("completion", "openai"),
    {
      name: "A",
      display_name: "Model A",
      max_input_tokens: 128000,
      max_output_tokens: 8192,
      supports_vision: true,
      supports_function_calling: true,
      supports_reasoning: true,
      reasoning_effort_options: ["high"]
    },
    "completion"
  );

  it("requires the new model's own limits and drops the catalog label and capabilities", () => {
    const draft = changeDraftName(suggested, "B");
    expect(isDraftComplete(draft, "completion")).toBe(false);
    expect(draftToWizardModel(draft)).toMatchObject({
      name: "B",
      displayName: "",
      maxInputTokens: undefined,
      maxOutputTokens: undefined,
      vision: false,
      reasoning: false,
      supportsToolCalling: false,
      reasoningEffortOptions: undefined
    });
    expect(draft.knownReasoningLevels).toEqual([]);
  });

  it("keeps a custom label, manual limits and form settings when correcting an ID", () => {
    const draft = changeDraftName(
      {
        ...suggested,
        displayName: "Custom",
        maxInputTokensStr: "8192",
        description: "Internal",
        hosting: "eu"
      },
      "B"
    );
    expect(draftToWizardModel(draft)).toMatchObject({
      displayName: "Custom",
      maxInputTokens: 8192,
      maxOutputTokens: undefined,
      description: "Internal",
      hosting: "eu"
    });
  });

  it("retains the origin of catalog values when a price lookup omits limits", () => {
    const refreshed = applyCatalogModelToDraft(
      suggested,
      { name: "A", input_cost_per_token: 0.000003 },
      "completion",
      "lookup"
    );
    expect(draftToWizardModel(refreshed)).toMatchObject({
      displayName: "Model A",
      maxInputTokens: 128000,
      maxOutputTokens: 8192,
      inputCostPerToken: 0.000003
    });
    expect(draftToWizardModel(changeDraftName(refreshed, "B"))).toMatchObject({
      displayName: "",
      maxInputTokens: undefined,
      maxOutputTokens: undefined,
      inputCostPerToken: null
    });
  });

  it("does not copy missing limits or capabilities between two catalog selections", () => {
    const next = applyCatalogModelToDraft(suggested, { name: "B" }, "completion");
    expect(draftToWizardModel(next)).toMatchObject({
      displayName: "B",
      maxInputTokens: undefined,
      maxOutputTokens: undefined,
      vision: false,
      reasoning: false,
      supportsToolCalling: false
    });
  });

  it("drops suggested embedding dimensions and input limit", () => {
    const model = applyCatalogModelToDraft(
      createEmptyDraft("embedding", "openai"),
      { name: "A", output_vector_size: 1536, max_input_tokens: 8191 },
      "embedding"
    );
    expect(draftToWizardModel(changeDraftName(model, "B"))).toMatchObject({
      dimensions: undefined,
      maxInput: undefined
    });
  });
});

describe("prices follow the selected deployment", () => {
  it.each(["completion", "embedding", "transcription", "image"] as const)(
    "drops the old %s price when the next model has no price",
    (kind) => {
      const priced = applyCatalogModelToDraft(
        createEmptyDraft(kind, "openai"),
        {
          name: "priced",
          input_cost_per_token: 0.0000025,
          output_cost_per_token: 0.00001,
          cost_per_minute: 0.003,
          cost_per_image: 0.04
        },
        kind
      );
      const unpriced = applyCatalogModelToDraft(priced, { name: "unpriced" }, kind);
      for (const draft of [unpriced, changeDraftName(priced, "typed-id")]) {
        expect(draftToWizardModel(draft)).toMatchObject({
          inputCostPerToken: null,
          outputCostPerToken: null,
          costPerMinute: null,
          costPerImage: null
        });
      }
    }
  );

  it("can select a catalog entry after a partial lookup on a manually typed ID", () => {
    const typed = changeDraftName(createEmptyDraft("completion", "openai"), "A");
    const lookup = applyCatalogModelToDraft(
      typed,
      { name: "A", input_cost_per_token: 0.000003 },
      "completion",
      "lookup"
    );
    const selected = applyCatalogModelToDraft(
      { ...lookup, inputCostPerTokenStr: "" },
      {
        name: "A",
        display_name: "Model A",
        max_input_tokens: 3000,
        max_output_tokens: 500,
        input_cost_per_token: 0.000003
      },
      "completion"
    );
    expect(isDraftComplete(selected, "completion")).toBe(true);
    expect(draftToWizardModel(selected)).toMatchObject({
      displayName: "Model A",
      inputCostPerToken: null
    });
  });

  it("fills only missing settings when selecting the typed ID after a partial lookup", () => {
    const typed = changeDraftName(createEmptyDraft("completion", "openai"), "A");
    const lookup = applyCatalogModelToDraft(
      typed,
      { name: "A", display_name: "Lookup label", input_cost_per_token: 0.000003 },
      "completion",
      "lookup"
    );
    const selected = applyCatalogModelToDraft(
      { ...lookup, displayName: "Custom label", maxInputTokensStr: "8000" },
      {
        name: "A",
        display_name: "Catalog label",
        max_input_tokens: 32000,
        max_output_tokens: 500
      },
      "completion"
    );
    expect(draftToWizardModel(selected)).toMatchObject({
      displayName: "Custom label",
      maxInputTokens: 8000,
      maxOutputTokens: 500
    });
    expect(draftToWizardModel(changeDraftName(selected, "B"))).toMatchObject({
      displayName: "Custom label",
      maxInputTokens: 8000,
      maxOutputTokens: undefined
    });
  });

  it("only refreshes a cleared catalog price after an explicit lookup", () => {
    const info = { name: "audio", cost_per_minute: 0.03 };
    const selected = applyCatalogModelToDraft(
      createEmptyDraft("transcription", "openai"),
      info,
      "transcription"
    );
    const cleared = { ...selected, costPerMinuteStr: "" };
    const other = applyCatalogModelToDraft(cleared, { name: "other" }, "transcription");
    const restored = applyCatalogModelToDraft(other, info, "transcription");
    expect(draftToWizardModel(restored).costPerMinute).toBeNull();
    expect(
      draftToWizardModel(applyCatalogModelToDraft(restored, info, "transcription", "lookup"))
        .costPerMinute
    ).toBe(0.03);
  });

  it("keeps zero prices and does not erase manual prices on a whitespace edit", () => {
    const draft = applyCatalogModelToDraft(
      createEmptyDraft("completion", "openai"),
      { name: "free-input", input_cost_per_token: 0, output_cost_per_token: 0.000001 },
      "completion"
    );
    expect(draftToWizardModel(changeDraftName(draft, " free-input "))).toMatchObject({
      inputCostPerToken: 0,
      outputCostPerToken: 0.000001
    });
  });
});

it("fills both embedding limits on a new model", () => {
  const next = applyCatalogModelToDraft(
    createEmptyDraft("embedding", "openai"),
    { name: "text-embedding-3-small", output_vector_size: 1536, max_input_tokens: 8191 },
    "embedding"
  );
  expect(draftToWizardModel(next)).toMatchObject({ dimensions: 1536, maxInput: 8191 });
});
