import { describe, expect, it } from "vitest";
import { makeFlow, makeStep } from "../flow-fixtures";
import { fillsTemplateField } from "./step-rules";
import { contractFields, variableGroups } from "./step-variables";

describe("variableGroups", () => {
  const flow = makeFlow({ steps: [makeStep(1), makeStep(2)] });
  const runTokens = (sectionVariables?: boolean) =>
    variableGroups({ flow, stepOrder: 2, sectionVariables })
      .filter((group) => group.type === "run")
      .flatMap((group) => group.entries.map((entry) => entry.token));

  const startEntries = (options: Partial<Parameters<typeof variableGroups>[0]> = {}) =>
    variableGroups({ flow, stepOrder: 2, ...options })
      .flatMap((group) => group.entries)
      .filter((entry) => entry.token.startsWith("indata_"));

  it("offers whole values for arguments but only text for Word fields", () => {
    expect(startEntries({ wholeValue: true }).map((entry) => entry.token)).toEqual([
      "indata_text",
      "indata_json"
    ]);
    expect(
      startEntries()
        .filter(fillsTemplateField)
        .map((entry) => entry.token)
    ).toEqual(["indata_text"]);
  });

  it("checks fields, uploads throughout the flow and unsaved changes to this step", () => {
    const form = makeFlow({ metadata_json: { form_schema: { fields: [{ name: "namn" }] } } });
    expect(startEntries({ flow: form })).toEqual([]);
    const currentStep = makeStep(2, { input_config: { runtime_input: { enabled: true } } });
    expect(startEntries({ currentStep })).toEqual([]);
    const withFiles = makeFlow({ steps: [makeStep(1), currentStep] });
    expect(startEntries({ flow: withFiles, stepOrder: 1 })).toEqual([]);
    expect(startEntries({ flow: withFiles, currentStep: makeStep(2) })).toHaveLength(2);
  });

  it("does not offer an alias that would resolve to a named step", () => {
    const currentStep = makeStep(2, { user_description: " indata_json " });
    expect(startEntries({ currentStep }).map((entry) => entry.token)).toEqual(["indata_text"]);
  });

  it("offers the section's number only to an instruction run once per section", () => {
    expect(runTokens()).toEqual(["indata_text", "indata_json", "datum", "föregående_steg"]);
    expect(runTokens(true)).toEqual([
      "indata_text",
      "indata_json",
      "datum",
      "section_index",
      "föregående_steg"
    ]);
  });
});

describe("contractFields", () => {
  it("types a nullable field by its first non-null type", () => {
    expect(
      contractFields({
        properties: {
          namn: { type: "string" },
          antal: { type: ["null", "integer"] },
          okänd: {}
        }
      })
    ).toEqual([
      { name: "namn", type: "string" },
      { name: "antal", type: "integer" },
      { name: "okänd", type: null }
    ]);
  });
});
