import type { CompletionModel, ImageModel, RerankModel, TranscriptionModel } from "@eneo/eneo-js";
import { describe, expect, it, vi } from "vitest";

vi.mock("$lib/paraglide/messages", () => ({
  m: new Proxy({}, { get: (_target, key) => () => String(key) })
}));

import {
  applyCatalogModelToDraft,
  completionCreateCapabilities,
  completionUpdateCapabilities,
  createEmptyDraft,
  declareStrictToolSchema,
  draftToWizardModel,
  findDraftCostOverflow,
  isDraftComplete,
  isStrictToolSchemaDeclared,
  lookedUpReasoningLevels,
  modelToDraft,
  reasoningLevelsPatch,
  setDraftModelName,
  completionUpdateCeilings,
  hasValidCompletionTokenBudgets,
  hasValidDeclaredCapacity,
  applyCatalogueCeilings,
  transcriptionCreateCapabilities,
  transcriptionUpdateCapabilities
} from "./draft";

function completionModel(
  capabilities: { supports_tool_calling?: boolean; supports_strict_tool_schema?: boolean } = {}
): CompletionModel {
  return {
    id: "m1",
    name: "gpt-old",
    nickname: "GPT",
    hosting: "eu",
    description: "",
    max_input_tokens: 128000,
    max_output_tokens: 4096,
    vision: false,
    reasoning: false,
    is_deprecated: false,
    supported_model_kwargs: {},
    token_limit: 128000,
    supports_tool_calling: capabilities.supports_tool_calling ?? true,
    supports_strict_tool_schema: capabilities.supports_strict_tool_schema ?? true
  };
}

describe("the strict tool-schema declaration belongs to one route", () => {
  it("is shown for a saved model while its identifier stays, and not sent unless touched", () => {
    const draft = modelToDraft(completionModel(), "completion");
    expect(isStrictToolSchemaDeclared(draft)).toBe(true);
    // Saving an unrelated field must not re-assert a declaration the server
    // may have withdrawn since the form was opened.
    expect(completionUpdateCapabilities(draft)).toEqual({
      vision: false,
      reasoning: false,
      supports_tool_calling: true
    });
  });

  it("becomes ineffective when the identifier is edited, and returns with it", () => {
    const draft = modelToDraft(completionModel(), "completion");
    draft.name = "gpt-new";
    expect(isStrictToolSchemaDeclared(draft)).toBe(false);
    draft.name = "gpt-old";
    expect(isStrictToolSchemaDeclared(draft)).toBe(true);
    // Untouched either way: the update leaves the flag to the server.
    expect("supports_strict_tool_schema" in completionUpdateCapabilities(draft)).toBe(false);
  });

  it("compares the identifier as a request submits it, so surrounding whitespace is no move", () => {
    const draft = modelToDraft(completionModel(), "completion");
    draft.name = " gpt-old ";
    expect(isStrictToolSchemaDeclared(draft)).toBe(true);
    expect(draftToWizardModel(draft).name).toBe("gpt-old");
    draft.name = " gpt-new ";
    declareStrictToolSchema(draft, true);
    expect(draft.strictToolSchemaRoute).toBe("gpt-new");
    expect(draftToWizardModel(draft).supportsStrictToolSchema).toBe(true);
  });

  it("is withdrawn or declared again for the new route only by an explicit choice", () => {
    const draft = modelToDraft(completionModel(), "completion");
    draft.name = "gpt-new";
    declareStrictToolSchema(draft, true);
    expect(draft.strictToolSchemaRoute).toBe("gpt-new");
    expect(completionUpdateCapabilities(draft)).toEqual({
      vision: false,
      reasoning: false,
      supports_tool_calling: true,
      supports_strict_tool_schema: true
    });
    declareStrictToolSchema(draft, false);
    expect(completionUpdateCapabilities(draft).supports_strict_tool_schema).toBe(false);
  });

  it("does not survive picking a catalog model with another identifier", () => {
    const draft = modelToDraft(completionModel(), "completion");
    const next = applyCatalogModelToDraft(
      draft,
      { name: "gpt-new", supports_function_calling: true },
      "completion"
    );
    expect(next.supportsToolCalling).toBe(true);
    expect(isStrictToolSchemaDeclared(next)).toBe(false);
    expect(draftToWizardModel(next).supportsStrictToolSchema).toBe(false);
  });

  it("creates with a total capability projection", () => {
    const draft = createEmptyDraft("completion", "openai");
    draft.name = "gpt-new";
    draft.supportsToolCalling = true;
    expect(completionCreateCapabilities(draftToWizardModel(draft))).toEqual({
      vision: false,
      reasoning: false,
      supports_tool_calling: true,
      supports_strict_tool_schema: false
    });
    declareStrictToolSchema(draft, true);
    expect(
      completionCreateCapabilities(draftToWizardModel(draft)).supports_strict_tool_schema
    ).toBe(true);
  });

  it("starts undeclared for a saved model without the flag", () => {
    const saved = modelToDraft(
      completionModel({ supports_strict_tool_schema: false }),
      "completion"
    );
    expect(isStrictToolSchemaDeclared(saved)).toBe(false);
    expect("supports_strict_tool_schema" in completionUpdateCapabilities(saved)).toBe(false);
  });
});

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

function transcriptionModel(supportsRealtime: boolean): TranscriptionModel {
  return {
    id: "tm-1",
    name: "pianissimo-sv",
    nickname: "Pianissimo",
    is_deprecated: false,
    cost_per_minute: null,
    provider_type: "hosted_vllm",
    supports_realtime: supportsRealtime,
    streams_live: false
  };
}

describe("live transcription on transcription models", () => {
  it("round-trips a saved model's flag into the create and update requests", () => {
    const draft = modelToDraft(transcriptionModel(true), "transcription");

    expect(transcriptionCreateCapabilities(draftToWizardModel(draft))).toEqual({
      supports_realtime: true
    });
    expect(transcriptionUpdateCapabilities(draft)).toEqual({ supports_realtime: true });
  });

  it("starts off, and an update states it even when off", () => {
    const created = createEmptyDraft("transcription", "hosted_vllm");
    expect(transcriptionCreateCapabilities(draftToWizardModel(created))).toEqual({
      supports_realtime: false
    });

    // The patch carries the flag either way, so turning it off reaches the server.
    const saved = modelToDraft(transcriptionModel(false), "transcription");
    expect(transcriptionUpdateCapabilities(saved)).toEqual({ supports_realtime: false });
  });
});

it("keeps both limits when the identifier changes, and back again", () => {
  const draft = modelToDraft(completionModel(), "completion");
  const original = draft.name;
  const input = draft.maxInputTokensStr;
  const output = draft.maxOutputTokensStr;
  setDraftModelName(draft, "route-b");
  setDraftModelName(draft, original);
  expect([draft.maxInputTokensStr, draft.maxOutputTokensStr]).toEqual([input, output]);
  // Untouched limits are left out of the patch, so the server keeps them.
  expect(completionUpdateCeilings(draft)).toEqual({});
  expect(draftToWizardModel(draft)).not.toHaveProperty("contextWindowTokens");
});

it("states only the ceilings the admin touched, and never sends a blank one", () => {
  const draft = modelToDraft(completionModel(), "completion");
  // An unrelated edit says nothing about capacity the admin never opened.
  expect(completionUpdateCeilings(draft)).toEqual({});

  draft.maxInputTokensStr = "400000";
  draft.maxInputTokensTouched = true;
  expect(completionUpdateCeilings(draft)).toEqual({ max_input_tokens: 400000 });

  draft.maxOutputTokensStr = "";
  draft.maxOutputTokensTouched = true;
  // The API refuses null; the save guard refuses the blank field first.
  expect(completionUpdateCeilings(draft)).toEqual({ max_input_tokens: 400000 });
});

it("keeps every capacity value when the route changes", () => {
  const draft = modelToDraft(completionModel(), "completion");
  const before = [draft.maxInputTokensStr, draft.maxOutputTokensStr];

  setDraftModelName(draft, "another-route");

  expect(before.every(Boolean)).toBe(true);
  expect([draft.maxInputTokensStr, draft.maxOutputTokensStr]).toEqual(before);
  expect(hasValidCompletionTokenBudgets(draft)).toBe(true);
  expect(completionUpdateCeilings(draft)).toEqual({});
});

it("requires both limits before a completion model can be saved", () => {
  const draft = modelToDraft(completionModel(), "completion");
  draft.maxInputTokensStr = "";
  expect(hasValidCompletionTokenBudgets(draft)).toBe(false);
  draft.maxInputTokensStr = "1000";
  draft.maxOutputTokensStr = "";
  expect(hasValidCompletionTokenBudgets(draft)).toBe(false);
  draft.maxOutputTokensStr = "500";
  expect(hasValidCompletionTokenBudgets(draft)).toBe(true);
});

it("holds an edit only to the capacity it states", () => {
  const draft = modelToDraft(completionModel(), "completion");
  draft.maxInputTokensStr = "";
  draft.maxOutputTokensStr = "";
  // A stated value has to be a positive whole number; that both are stated
  // is hasValidCompletionTokenBudgets' concern.
  expect(hasValidDeclaredCapacity(draft)).toBe(true);
  draft.maxInputTokensStr = "0";
  expect(hasValidDeclaredCapacity(draft)).toBe(false);
  draft.maxInputTokensStr = "-5";
  expect(hasValidDeclaredCapacity(draft)).toBe(false);
  draft.maxInputTokensStr = "1000";
  expect(hasValidDeclaredCapacity(draft)).toBe(true);
});

it("declares only the ceilings a catalogue answer actually states", () => {
  const draft = modelToDraft(completionModel(), "completion");
  draft.maxInputTokensStr = "32000";
  draft.maxOutputTokensStr = "4000";

  // The catalogue knows this route's output ceiling but not its input one.
  applyCatalogueCeilings(draft, { max_input_tokens: null, max_output_tokens: 8000 });

  expect(draft.maxOutputTokensStr).toBe("8000");
  expect(draft.maxInputTokensStr).toBe("32000");
  // The unstated dimension is not a declaration, so a save stays silent about
  // it and the stored limit is kept.
  expect(completionUpdateCeilings(draft)).toEqual({ max_output_tokens: 8000 });

  applyCatalogueCeilings(draft, { max_input_tokens: 64000 });
  expect(completionUpdateCeilings(draft)).toEqual({
    max_input_tokens: 64000,
    max_output_tokens: 8000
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
