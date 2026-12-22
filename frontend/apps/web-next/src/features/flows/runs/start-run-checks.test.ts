import { describe, expect, it } from "vitest";
import { makeContract, makeInput } from "./run-fixtures";
import {
  fitRunLabel,
  inputsComeFirst,
  reusedInput,
  reuseProposal,
  RUN_LABEL_MAX_LENGTH,
  startSummary,
  summaryIsEmpty,
  takesReusableInput,
  withRunLabel
} from "./start-run-checks";

describe("inputsComeFirst", () => {
  it("leads with required files only when every field is optional", () => {
    const required = { required: true };
    const optional = { required: false };
    expect(inputsComeFirst([required], [optional, optional])).toBe(true);
    expect(inputsComeFirst([required], [])).toBe(true);
    expect(inputsComeFirst([required], [optional, required])).toBe(false);
    expect(inputsComeFirst([optional], [optional])).toBe(false);
    expect(inputsComeFirst([], [optional])).toBe(false);
  });
});

describe("fitRunLabel", () => {
  it("keeps a name on one line", () => {
    expect(fitRunLabel("Ärende\n123\t4")).toEqual({ label: "Ärende 123 4", cut: false });
  });

  it("cuts a name past the limit, counting characters as the core does", () => {
    const long = "🙂".repeat(RUN_LABEL_MAX_LENGTH + 5);
    const fitted = fitRunLabel(long);
    expect(Array.from(fitted.label)).toHaveLength(RUN_LABEL_MAX_LENGTH);
    expect(fitted.cut).toBe(true);
    expect(fitRunLabel("🙂".repeat(RUN_LABEL_MAX_LENGTH)).cut).toBe(false);
  });
});

describe("withRunLabel", () => {
  it("sends the trimmed name and leaves a blank one out", () => {
    expect(withRunLabel({ expected_flow_version: 4 }, "  Ärende 123 ")).toEqual({
      expected_flow_version: 4,
      run_label: "Ärende 123"
    });
    expect(withRunLabel({ expected_flow_version: 4 }, "   ")).toEqual({
      expected_flow_version: 4
    });
  });
});

describe("reusedInput", () => {
  const form = makeContract({
    form_fields: [
      { name: "arende", label: "Ärende", type: "text" },
      { name: "antal", label: "Antal", type: "number" },
      { name: "taggar", label: "Taggar", type: "multiselect", options: ["a", "b"] },
      { name: "lista", label: "Lista", type: "list" },
      { name: "ny", label: "Nytt fält", type: "text" }
    ],
    steps_requiring_input: [makeInput()]
  });

  it("keeps a previous answer intact when the entire string is a current option", () => {
    const current = makeContract({
      form_fields: [
        { name: "val", label: "Val", type: "multiselect", options: ["Norr", "Öst", "Norr, Öst"] }
      ]
    });
    expect(reusedInput(current, { val: "Norr, Öst" }).values.val).toEqual(["Norr, Öst"]);
  });

  it("gives each field of the form the value the run sent, and leaves a new field empty", () => {
    expect(
      reusedInput(form, {
        arende: "Bygglov",
        antal: 3,
        taggar: ["a", "b"],
        lista: "ett, två ,",
        borttaget: "x"
      })
    ).toEqual({
      values: { arende: "Bygglov", antal: "3", taggar: ["a", "b"], lista: ["ett", "två"], ny: "" },
      freeText: null
    });
  });

  it("reads an empty or unreadable value as empty", () => {
    expect(reusedInput(form, { arende: null, antal: { x: 1 }, taggar: "a" }).values).toEqual({
      arende: "",
      antal: "",
      taggar: ["a"],
      lista: [],
      ny: ""
    });
  });

  it("gives a free-text form the run's text, and keeps the form's when the run sent none", () => {
    const free = makeContract();
    expect(reusedInput(free, { text: "Hej" })).toEqual({ values: {}, freeText: "Hej" });
    expect(reusedInput(free, { arende: "Bygglov" }).freeText).toBeNull();
    expect(reusedInput(free, null).freeText).toBeNull();
  });
});

describe("reuseProposal", () => {
  const form = makeContract({
    form_fields: [
      { name: "case", label: "Ärende", type: "text" },
      { name: "count", label: "Antal", type: "number" },
      { name: "tags", label: "Taggar", type: "multiselect", options: ["a"] }
    ]
  });

  it("offers no clears when all previous answers are missing or already present", () => {
    const values = { case: "Eget", count: "0" };
    for (const payload of [null, {}, { count: 0, tags: [] }]) {
      const proposal = reuseProposal(form, payload, values, "");
      expect(proposal.changes).toEqual([]);
      expect(proposal.replaces).toBe(false);
      expect(proposal.skipped).toBe(false);
    }
  });

  it("proposes the whole replacement, including fields to clear, and skips unavailable options", () => {
    const proposal = reuseProposal(form, { count: 0, tags: ["a", "b"] }, { case: "Eget" }, "");
    expect(proposal).toMatchObject({
      changes: [
        { field: { name: "case" }, value: "" },
        { field: { name: "count" }, value: "0" }
      ],
      replaces: true,
      skipped: true
    });
  });

  it("does not offer to clear blank fields while filling a different answer", () => {
    const proposal = reuseProposal(
      { ...form, requires_text_input: true },
      { count: 0 },
      { case: "  ", tags: [" "] },
      "\n"
    );
    expect(proposal.replaces).toBe(false);
    expect(proposal.changes).toMatchObject([{ field: { name: "count" }, value: "0" }]);
  });

  it("ignores redundant list entries and number padding but preserves spaces in text", () => {
    const contract = makeContract({
      form_fields: [...(form.form_fields ?? []), { name: "items", label: "Lista", type: "list" }]
    });
    const proposal = reuseProposal(
      contract,
      { tags: ["a"], items: ["A", "B"], case: "A", count: 0 },
      { tags: ["a", " "], items: ["A", " B ", "", "A"], case: "  A", count: "0 " },
      ""
    );
    expect(proposal.changes).toMatchObject([
      { field: { name: "case" }, current: "  A", value: "A" }
    ]);
  });

  it("never silently combines current free text with earlier form fields", () => {
    const mixed = { ...form, requires_text_input: true };
    const proposal = reuseProposal(mixed, { case: "Tidigare" }, {}, "Nuvarande");
    expect(proposal.replaces).toBe(true);
    expect(proposal.changes).toContainEqual({ field: null, current: "Nuvarande", value: "" });
  });
});

describe("takesReusableInput", () => {
  it("does not mix earlier answers with JSON for the new run", () => {
    expect(
      takesReusableInput(
        makeContract({
          requires_json_input: true,
          form_fields: [{ name: "a", label: "A", type: "text" }]
        })
      )
    ).toBe(false);
  });

  it("is true for a form with fields or a free text, and false for files only", () => {
    expect(takesReusableInput(makeContract())).toBe(true);
    expect(
      takesReusableInput(makeContract({ form_fields: [{ name: "a", label: "A", type: "text" }] }))
    ).toBe(true);
    expect(takesReusableInput(makeContract({ steps_requiring_input: [makeInput()] }))).toBe(false);
  });
});

describe("startSummary", () => {
  const audioChoices = {
    singleRecording: new Set<string>(),
    speakerLabels: null,
    maxSpeakers: null
  };
  const contract = makeContract({
    form_fields: [
      { name: "arende", label: "Ärende", type: "text", required: true, order: 1 },
      { name: "taggar", label: "Taggar", type: "list", order: 2 },
      { name: "prio", label: "Prioritet", type: "select", options: ["Hög"], order: 3 }
    ],
    steps_requiring_input: [
      makeInput({ step_id: "step-2", step_order: 2, label: "Bilagor" }),
      makeInput({ step_id: "step-1", step_order: 1, label: "Brevet" })
    ]
  });

  it("lists the name, the fields given a value and each step's stored files in order", () => {
    const summary = startSummary(contract, {
      ...audioChoices,
      runLabel: "  Ärende 12 ",
      values: { arende: " Bygglov ", taggar: [" a ", "", "b"], prio: "" },
      freeText: "ignored",
      uploads: {
        "step-2": [
          { key: "k2", name: "bilaga.pdf", size: 5, mimetype: "", state: "done", fileId: "f2" }
        ],
        "step-1": [
          { key: "k1", name: "brev.pdf", size: 3, mimetype: "", state: "done", fileId: "f1" },
          { key: "k3", name: "trasig.pdf", size: 1, mimetype: "", state: "failed" }
        ]
      }
    });
    expect(summary.runLabel).toBe("Ärende 12");
    expect(summary.fields.map(({ field, value }) => [field.name, value])).toEqual([
      ["arende", " Bygglov "],
      ["taggar", ["a", "b"]]
    ]);
    expect(summary.freeText).toBeNull();
    expect(
      summary.files.map(({ input, files }) => [input.step_id, files.map((f) => f.name)])
    ).toEqual([
      ["step-1", ["brev.pdf"]],
      ["step-2", ["bilaga.pdf"]]
    ]);
  });

  it.each([
    { field: "antal", answer: "3", limit: null, expected: 3 },
    { field: "antal", answer: "", limit: null, expected: 6 },
    { field: null, answer: "", limit: 1, expected: 1 }
  ])(
    "shows the speaker limit from $field or the run ($limit) as $expected",
    ({ field, answer, limit, expected }) => {
      const audio = makeContract({
        steps_requiring_input: [makeInput({ input_format: "audio" })],
        form_fields: [{ name: "antal", label: "Antal", type: "number", required: false }],
        transcription: {
          live: { available: false },
          speaker_labels: {
            default: true,
            selectable: true,
            required: false,
            unavailable_reason: null
          },
          max_speakers: { default: 6, form_field: field, participants_field: null }
        }
      });
      const summary = startSummary(audio, {
        ...audioChoices,
        runLabel: "",
        freeText: "",
        values: { antal: answer },
        maxSpeakers: limit,
        uploads: {
          "step-1": [
            { key: "a", fileId: "f", name: "a.wav", size: 2, mimetype: "audio/wav", state: "done" }
          ]
        }
      });
      expect(summary.speakers).toEqual({ enabled: true, max: expected });
    }
  );

  it("carries the free text of a form that takes one, and is empty when nothing is filled in", () => {
    const free = makeContract();
    const choices = { runLabel: " ", values: {}, uploads: {} };
    expect(
      startSummary(free, { ...audioChoices, ...choices, freeText: " Hej\nhej " }).freeText
    ).toBe(" Hej\nhej ");
    expect(summaryIsEmpty(startSummary(free, { ...audioChoices, ...choices, freeText: "" }))).toBe(
      true
    );
  });
});
