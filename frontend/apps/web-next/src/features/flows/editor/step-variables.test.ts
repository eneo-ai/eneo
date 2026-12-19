import { describe, expect, it } from "vitest";
import { makeFlow, makeStep } from "../flow-fixtures";
import { fillsTemplateField } from "./step-rules";
import { contractFields, variableGroups, withDocumentText } from "./step-variables";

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

  it("offers explicit text and JSON alongside fields and uploads, including unsaved edits", () => {
    const form = makeFlow({ metadata_json: { form_schema: { fields: [{ name: "namn" }] } } });
    expect(startEntries({ flow: form })).toHaveLength(2);
    const currentStep = makeStep(2, { input_config: { runtime_input: { enabled: true } } });
    expect(startEntries({ currentStep })).toHaveLength(2);
    const withFiles = makeFlow({ steps: [makeStep(1), currentStep] });
    expect(startEntries({ flow: withFiles, stepOrder: 1 })).toHaveLength(2);
    expect(
      variableGroups({ flow: form, stepOrder: 2, currentStep }).flatMap((group) =>
        group.entries.map((entry) => entry.token)
      )
    ).toEqual(
      expect.arrayContaining(["flow_input.namn", "indata_text", "indata_json", "step_input.text"])
    );
  });

  it("offers mixed inputs for a file source only when the step collects the file", () => {
    const input = { input_source: "flow_input", input_type: "audio" } as const;
    expect(startEntries({ currentStep: makeStep(1, input) })).toEqual([]);
    const step = makeStep(1, {
      ...input,
      input_config: { runtime_input: { enabled: true, input_format: "audio" } }
    });
    expect(startEntries({ currentStep: step })).toHaveLength(2);
  });

  it("adds a plain document choice only to the composition without changing shared menus", () => {
    const currentStep = makeStep(2, { input_config: { runtime_input: { enabled: true } } });
    const groups = variableGroups({ flow, stepOrder: 2, currentStep });
    const uploads = (source: typeof groups) =>
      source
        .flatMap((group) => group.entries.map(({ token }) => token))
        .filter((token) => token.startsWith("step_input."));
    expect(uploads(withDocumentText(groups))).toEqual([
      "step_input.document_text",
      "step_input.text"
    ]);
    expect(uploads(groups)).toEqual(["step_input.text"]);
    expect(uploads(withDocumentText(variableGroups({ flow, stepOrder: 2 })))).toEqual([]);
  });

  it("omits a run input alias that matches a step name", () => {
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
