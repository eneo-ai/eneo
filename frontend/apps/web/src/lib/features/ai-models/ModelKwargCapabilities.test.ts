import { expect, test } from "vitest";
import {
  filterSupportedModelKwargs,
  getModelKwargOptionLabel,
  getModelSpecificKwargNames,
  orderReasoningEfforts,
  REASONING_EFFORT_LEVELS,
  shouldShowModelSpecificParametersInfo,
  supportsBehaviorPresets,
  type CompletionModelWithSupportedKwargs
} from "./ModelKwargCapabilities";

function model(
  supported_model_kwargs: CompletionModelWithSupportedKwargs["supported_model_kwargs"]
): CompletionModelWithSupportedKwargs {
  return { supported_model_kwargs };
}

test("behavior presets are available when the model supports temperature", () => {
  expect(
    supportsBehaviorPresets(
      model({
        temperature: { supported: true, control: "slider", minimum: 0, maximum: 2, step: 0.01 },
        reasoning_effort: { supported: false }
      })
    )
  ).toBe(true);
});

test("model-specific info appears only when presets are replaced by real controls", () => {
  expect(
    shouldShowModelSpecificParametersInfo(
      model({
        temperature: { supported: false },
        reasoning_effort: { supported: true, control: "select", options: ["low", "medium", "high"] }
      })
    )
  ).toBe(true);

  expect(
    shouldShowModelSpecificParametersInfo(
      model({
        temperature: { supported: false },
        reasoning_effort: { supported: false }
      })
    )
  ).toBe(false);
});

test("model settings ignores behavior-only temperature and returns advanced controls", () => {
  expect(
    getModelSpecificKwargNames(
      model({
        temperature: { supported: true, control: "slider", minimum: 0, maximum: 2, step: 0.01 },
        top_p: { supported: true, control: "slider", minimum: 0, maximum: 1, step: 0.01 },
        presence_penalty: {
          supported: true,
          control: "slider",
          minimum: -2,
          maximum: 2,
          step: 0.1
        },
        frequency_penalty: { supported: false },
        top_k: { supported: true, control: "slider", minimum: 1, step: 1 }
      })
    )
  ).toEqual(["top_p", "presence_penalty", "top_k"]);
});

test("unsupported model kwargs are removed before saving", () => {
  expect(
    filterSupportedModelKwargs(
      {
        temperature: 0.2,
        top_p: 0.8,
        reasoning_effort: "high",
        verbosity: "low"
      },
      model({
        temperature: { supported: false },
        top_p: { supported: false },
        reasoning_effort: { supported: true, control: "select", options: ["low", "high"] },
        verbosity: { supported: false }
      })
    )
  ).toEqual({ reasoning_effort: "high" });
});

test("orders the levels of several models from least to most effort, each once", () => {
  expect(
    orderReasoningEfforts(["low", "medium", "high", "none", "minimal", "low", "xhigh", "max"])
  ).toEqual([...REASONING_EFFORT_LEVELS]);
});

test("keeps a level with no known name after the named ones, in the order met", () => {
  expect(orderReasoningEfforts(["thorough", "high", "eco", "low"])).toEqual([
    "low",
    "high",
    "thorough",
    "eco"
  ]);
});

test("lists the named levels from least to most effort", () => {
  // The list is the order the names are written in; the type check keeps the
  // names themselves in step with the API's.
  expect(REASONING_EFFORT_LEVELS).toEqual([
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max"
  ]);
});

test("shows a level with no known name as it is written", () => {
  expect(getModelKwargOptionLabel("later_word")).toBe("later word");
  expect(getModelKwargOptionLabel("constructor")).toBe("constructor");
  expect(getModelKwargOptionLabel("high")).not.toBe("high");
});
