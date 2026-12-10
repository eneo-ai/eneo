import { describe, expect, it } from "vitest";
import {
  effectiveReasoningEffort,
  orderedReasoningEfforts,
  reasoningEffortLabel,
  reasoningEffortOptions,
  reasoningNeedleAngle
} from "./reasoning-effort";

const t = (key: string) => `<${key}>`;

describe("reasoningEffortOptions", () => {
  it("lists the levels of a model that offers a choice", () => {
    expect(
      reasoningEffortOptions({
        supported_model_kwargs: {
          reasoning_effort: { supported: true, control: "select", options: ["low", "high"] }
        }
      })
    ).toEqual(["low", "high"]);
  });

  it("is empty without reasoning, with a slider control, or without a model", () => {
    expect(reasoningEffortOptions({ supported_model_kwargs: {} })).toEqual([]);
    expect(
      reasoningEffortOptions({
        supported_model_kwargs: { reasoning_effort: { supported: false, options: ["low"] } }
      })
    ).toEqual([]);
    expect(
      reasoningEffortOptions({
        supported_model_kwargs: { reasoning_effort: { supported: true, control: "slider" } }
      })
    ).toEqual([]);
    expect(reasoningEffortOptions(null)).toEqual([]);
    expect(reasoningEffortOptions(undefined)).toEqual([]);
  });
});

describe("effectiveReasoningEffort", () => {
  const options = ["low", "medium", "high"];

  it("prefers the stored level, then the policy default, when the model offers them", () => {
    expect(effectiveReasoningEffort({ stored: "high", policyDefault: "low", options })).toBe(
      "high"
    );
    expect(effectiveReasoningEffort({ stored: null, policyDefault: "low", options })).toBe("low");
    expect(effectiveReasoningEffort({ stored: "xhigh", policyDefault: "low", options })).toBe(
      "low"
    );
    expect(effectiveReasoningEffort({ stored: null, policyDefault: "max", options })).toBeNull();
    expect(
      effectiveReasoningEffort({ stored: undefined, policyDefault: undefined, options })
    ).toBeNull();
  });
});

describe("orderedReasoningEfforts", () => {
  it("lists the levels of several models once each, from least to most effort", () => {
    expect(
      orderedReasoningEfforts(["low", "medium", "high", "none", "minimal", "low", "xhigh", "max"])
    ).toEqual(["none", "minimal", "low", "medium", "high", "xhigh", "max"]);
  });

  it("keeps a level it has no name for after the named ones, in the order met", () => {
    expect(orderedReasoningEfforts(["thorough", "high", "eco", "low"])).toEqual([
      "low",
      "high",
      "thorough",
      "eco"
    ]);
  });
});

describe("reasoningEffortLabel", () => {
  it("translates the known levels and shows others as written", () => {
    expect(reasoningEffortLabel("none", t)).toBe("<none>");
    expect(reasoningEffortLabel("minimal", t)).toBe("<parameter_option_minimal>");
    expect(reasoningEffortLabel("xhigh", t)).toBe("<parameter_option_extra_high>");
    expect(reasoningEffortLabel("max", t)).toBe("<parameter_option_maximum>");
    expect(reasoningEffortLabel("ultra_deep", t)).toBe("ultra deep");
    expect(reasoningEffortLabel("constructor", t)).toBe("constructor");
  });
});

describe("reasoningNeedleAngle", () => {
  const ALL = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

  it("turns left of straight up for less effort and right of it for more", () => {
    const angles = ALL.map((level) => reasoningNeedleAngle(level, ALL));
    expect(angles).toEqual([-105, -75, -45, 0, 45, 75, 105]);
  });

  it("points a named level the same way whatever else the model offers", () => {
    expect(reasoningNeedleAngle("high", ["low", "medium", "high"])).toBe(45);
    expect(reasoningNeedleAngle("high", ALL)).toBe(45);
    expect(reasoningNeedleAngle("high", ["none", "low", "medium", "high", "xhigh"])).toBe(45);
  });

  it("places a level it has no name for by where it stands among the model's own", () => {
    const own = ["eco", "balanced", "thorough", "deep", "deepest"];
    expect(own.map((level) => reasoningNeedleAngle(level, own))).toEqual([
      -105, -52.5, 0, 52.5, 105
    ]);
    // Nothing to stand among: straight up.
    expect(reasoningNeedleAngle("solo", ["solo"])).toBe(0);
    expect(reasoningNeedleAngle("gone", own)).toBe(0);
  });

  it("has no angle without a level", () => {
    expect(reasoningNeedleAngle(null, ALL)).toBeNull();
  });
});
