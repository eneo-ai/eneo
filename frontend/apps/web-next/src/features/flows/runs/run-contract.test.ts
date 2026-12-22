import { describe, expect, it } from "vitest";
import { EneoApiError } from "@/lib/api/errors";
import {
  blockingTemplates,
  budgetFileKeys,
  exceedsAggregate,
  fieldProblem,
  fieldProblems,
  inputPayload,
  inputProblem,
  labelsSpeakers,
  offersMaxSpeakers,
  offersSingleRecording,
  orderedFields,
  recordedAsOne,
  refusalTargets,
  runRequest,
  speakersBlockRun,
  takesFreeText,
  withLiveTranscripts,
  type RecordingPartInfo,
  type UploadEntry
} from "./run-contract";
import { makeContract, makeInput } from "./run-fixtures";
import type { RunFormField } from "./runs-api";

const field = (overrides: Partial<RunFormField>): RunFormField => ({
  name: "namn",
  type: "text",
  required: false,
  ...overrides
});

const done = (fileId: string): UploadEntry => ({
  key: fileId,
  name: `${fileId}.pdf`,
  size: 10,
  mimetype: "application/pdf",
  state: "done",
  fileId
});

describe("orderedFields", () => {
  it("orders by `order`, then as listed", () => {
    const contract = makeContract({
      form_fields: [
        field({ name: "c", order: 3 }),
        field({ name: "b" }),
        field({ name: "a", order: 1 })
      ]
    });
    expect(orderedFields(contract).map((item) => item.name)).toEqual(["a", "b", "c"]);
  });
});

describe("fieldProblem", () => {
  it("only requires a positive integer when a number sets the speaker limit", () => {
    const fields = [field({ name: "antal", type: "number", required: false })];
    for (const antal of ["0", "-1", "2.5", "10000000000000000"]) {
      expect(fieldProblems(fields, { antal }, "antal")).toEqual({ antal: "speakerCount" });
      expect(fieldProblems(fields, { antal })).toEqual({});
    }
    expect(fieldProblems(fields, { antal: "" }, "antal")).toEqual({});
    expect(fieldProblems(fields, { antal: "1" }, "antal")).toEqual({});
  });

  it("asks for a required value, single or several", () => {
    expect(fieldProblem(field({ required: true }), "  ")).toBe("required");
    expect(fieldProblem(field({ required: true, type: "list" }), ["", " "])).toBe("required");
    expect(fieldProblem(field({ required: false }), "")).toBeNull();
  });

  it.each(["10000000000000000", "+1.00e16", "-9007199254740992.0", ".5", "1.20e1"])(
    "can send %s without changing its value",
    (value) => expect(fieldProblem(field({ type: "number" }), value)).toBeNull()
  );

  it.each([
    "9007199254740993",
    "-9007199254740993.0",
    "9.007199254740993e15",
    "1e-500",
    "0.10000000000000001"
  ])("cannot send %s without changing its value", (value) =>
    expect(fieldProblem(field({ type: "number" }), value)).toBe("range")
  );

  it("checks numbers, dates and choices as the core does", () => {
    expect(fieldProblem(field({ type: "number" }), "12.5")).toBeNull();
    expect(fieldProblem(field({ type: "number" }), "1e400")).toBe("number");
    expect(fieldProblem(field({ type: "number" }), "tolv")).toBe("number");
    expect(fieldProblem(field({ type: "date" }), "2026-02-30")).toBe("date");
    expect(fieldProblem(field({ type: "date" }), "2026-10-21")).toBeNull();
    expect(fieldProblem(field({ type: "select", options: ["Ja"] }), "Nej")).toBe("option");
    expect(fieldProblem(field({ type: "multiselect", options: ["A", "B"] }), ["A", "C"])).toBe(
      "option"
    );
  });
});

describe("inputPayload", () => {
  it("sends each field by name; an empty optional number or choice is null", () => {
    const contract = makeContract({
      form_fields: [
        field({ name: "text", type: "text" }),
        field({ name: "antal", type: "number" }),
        field({ name: "val", type: "select", options: ["A"] }),
        field({ name: "lista", type: "list" })
      ]
    });
    expect(
      inputPayload(contract, { text: "Hej", antal: "3", val: "", lista: ["a", " ", "b "] }, "")
    ).toEqual({ text: "Hej", antal: 3, val: null, lista: ["a", "b"] });
  });

  it("preserves explicit text with named answers and drops withdrawn JSON keys", () => {
    const contract = makeContract({
      form_fields: [field({ name: "antal", type: "number" })],
      requires_text_input: true
    });
    expect(inputPayload(contract, { antal: "0" }, "Text", { json: [1] })).toEqual({
      antal: 0,
      text: "Text"
    });
  });

  it("omits stale text when the published flow no longer reads it", () => {
    const contract = makeContract({ uses_flow_input: false });
    expect(inputPayload(contract, {}, "Brevet")).toEqual({});
  });

  it("sends free text when the flow has neither fields nor uploads", () => {
    const contract = makeContract({ form_fields: [], steps_requiring_input: [] });
    expect(takesFreeText(contract)).toBe(true);
    expect(inputPayload(contract, {}, "Brevet")).toEqual({ text: "Brevet" });
  });
});

it("tracks only the submitted uses included in the server's total", () => {
  const inputs = [
    makeInput({ step_id: "a" }),
    makeInput({ step_id: "b" }),
    makeInput({ step_id: "c", input_format: "audio" })
  ];
  const uploads = {
    a: [done("doc"), done("scan")],
    b: [{ ...done("doc"), key: "reuse" }],
    c: [done("recording")]
  };
  expect(budgetFileKeys(inputs, uploads)).toEqual([]);
  expect(budgetFileKeys(inputs, uploads, new Set())).toEqual([]);
  expect(budgetFileKeys(inputs, uploads, new Set(["doc"]))).toEqual(["doc", "reuse"]);
  expect(budgetFileKeys(inputs, uploads, new Set(["recording"]))).toEqual(["recording"]);
});

describe("inputProblem", () => {
  it("only blocks a verified empty document at a step that needs its text", () => {
    const strict = makeInput({ requires_text_per_document: true, required: false });
    const empty = { ...done("scan"), hasText: false };
    expect(inputProblem(strict, [done("letter"), empty])).toBe("document_text");
    expect(inputProblem({ ...strict, input_format: "file" }, [empty])).toBe("document_text");
    expect(inputProblem(makeInput({ input_format: "file" }), [empty])).toBeNull();
    expect(inputProblem(strict, [])).toBeNull();
    expect(inputProblem(strict, [{ ...empty, hasText: null }, done("old")])).toBeNull();
    expect(inputProblem(makeInput(), [empty])).toBeNull();
    expect(inputProblem({ ...strict, input_format: "audio" }, [empty])).toBeNull();
  });

  const input = makeInput({ required: true, max_files: 2 });

  it("keeps the reason for a rejected replacement if the step no longer requires text", () => {
    const scan = { ...done("scan"), state: "failed" as const, hasText: false, refused: true };
    expect(inputProblem(makeInput({ input_format: "file" }), [done("letter"), scan])).toBe(
      "document_text"
    );
  });

  it("keeps attachments when a step moves but blocks reuse after its purpose or limits change", () => {
    const entries = [{ ...done("a"), selectedFor: input }];
    expect(inputProblem({ ...input, step_order: 2 }, entries)).toBeNull();
    expect(inputProblem({ ...input, label: "Ny mottagare" }, entries)).toBe("changed");
    expect(inputProblem({ ...input, max_file_size_bytes: 5 }, entries)).toBe("changed");
  });

  it("waits for uploads and names a failed one", () => {
    expect(inputProblem(input, [{ ...done("a"), state: "uploading" }])).toBe("uploading");
    expect(inputProblem(input, [done("a"), { ...done("b"), state: "failed" }])).toBe("failed");
  });

  it("requires an explicit removal before continuing with a partial selection", () => {
    const refused = { ...done("b"), state: "failed" as const, refused: true };
    expect(inputProblem(input, [done("a"), refused])).toBe("refused");
  });

  it("asks for a required file and keeps to the step's count", () => {
    expect(inputProblem(input, [])).toBe("required");
    expect(inputProblem(input, [done("a"), done("b"), done("c")])).toBe("too_many");
    expect(inputProblem(input, [done("a")])).toBeNull();
  });

  it("counts a shared file for each current step but skips withdrawn steps", () => {
    const contract = makeContract({
      aggregate_max_files: 2,
      steps_requiring_input: [makeInput({ step_id: "s1" }), makeInput({ step_id: "s2" })]
    });
    const files = { s1: [done("a")], s2: [done("a"), done("c")] };
    expect(exceedsAggregate(contract, files)).toBe(true);
    expect(exceedsAggregate({ ...contract, aggregate_max_files: null }, files)).toBe(false);
    expect(
      exceedsAggregate(
        { ...contract, steps_requiring_input: [makeInput({ step_id: "s2" })] },
        files
      )
    ).toBe(false);
  });
});

describe("blocking states", () => {
  it("blocks on templates that need action or are unavailable", () => {
    const contract = makeContract({
      template_readiness: [
        { step_id: "s1", status: "ready" },
        { step_id: "s2", status: "read_only" },
        { step_id: "s3", status: "needs_action", template_name: "Beslut" }
      ]
    });
    expect(blockingTemplates(contract).map((item) => item.step_id)).toEqual(["s3"]);
  });

  it("blocks only when speaker labels are required and unavailable", () => {
    const transcription = (required: boolean) =>
      makeContract({
        transcription: {
          live: { available: false },
          speaker_labels: {
            default: true,
            required,
            selectable: false,
            unavailable_reason: "not_chosen"
          }
        }
      });
    expect(speakersBlockRun(transcription(true))).toBe(true);
    expect(speakersBlockRun(transcription(false))).toBe(false);
  });
});

describe("runRequest", () => {
  const audio = makeInput({ step_id: "s1", input_format: "audio", required: true });
  const contract = makeContract({
    published_flow_version: 7,
    form_fields: [field({ name: "ärende", required: true })],
    steps_requiring_input: [audio],
    transcription: {
      live: { available: false },
      single_recording: true,
      max_speakers: { default: 4, form_field: null, participants_field: null },
      speaker_labels: {
        default: false,
        required: false,
        selectable: true,
        unavailable_reason: null
      }
    }
  });

  it("pins the published version and sends files per step", () => {
    const body = runRequest(contract, {
      values: { ärende: "Bygglov" },
      freeText: "",
      uploads: { s1: [done("f1"), done("f2")] },
      singleRecording: new Set(["s1"]),
      speakerLabels: true,
      maxSpeakers: 3
    });
    expect(body).toEqual({
      expected_flow_version: 7,
      input_payload_json: { ärende: "Bygglov" },
      step_inputs: { s1: { file_ids: ["f1", "f2"], single_recording: true } },
      speaker_labels: true,
      max_speakers: 3
    });
  });

  it("leaves out choices the person did not make or the flow does not offer", () => {
    const body = runRequest(contract, {
      values: { ärende: "Bygglov" },
      freeText: "",
      uploads: { s1: [done("f1")] },
      singleRecording: new Set(["s1"]),
      speakerLabels: null,
      maxSpeakers: 3
    });
    // One file is not "parts of a recording"; speakers are off by default, so no bound.
    expect(body).toEqual({
      expected_flow_version: 7,
      input_payload_json: { ärende: "Bygglov" },
      step_inputs: { s1: { file_ids: ["f1"] } }
    });
    expect(labelsSpeakers(contract, null)).toBe(false);
    expect(offersMaxSpeakers(contract, null)).toBe(false);
    expect(offersSingleRecording(contract, audio, [done("f1")])).toBe(false);
  });

  it("sends the parts of one recording made in the form as one, without asking", () => {
    const part = (fileId: string, index: number): UploadEntry => ({
      ...done(fileId),
      recording: { sessionId: "rec-1", index, durationMs: 60_000, streamed: false }
    });
    const parts = [part("f1", 0), part("f2", 1)];
    expect(recordedAsOne(parts)).toBe(true);
    expect(recordedAsOne([part("f1", 0), done("f2")])).toBe(false);
    expect(offersSingleRecording(contract, audio, parts)).toBe(false);
    const body = runRequest(contract, {
      values: { ärende: "Bygglov" },
      freeText: "",
      uploads: { s1: parts },
      singleRecording: new Set(),
      speakerLabels: null,
      maxSpeakers: null
    });
    expect(body.step_inputs).toEqual({ s1: { file_ids: ["f1", "f2"], single_recording: true } });
  });

  describe("a streamed recording", () => {
    const choices = {
      values: { ärende: "Bygglov" },
      freeText: "",
      singleRecording: new Set<string>(),
      speakerLabels: null,
      maxSpeakers: null
    };
    const part = (
      fileId: string,
      index: number,
      recording: Partial<RecordingPartInfo> = {}
    ): UploadEntry => ({
      ...done(fileId),
      recording: { sessionId: "rec-1", index, durationMs: 60_000, streamed: true, ...recording }
    });
    const parts = [part("f1", 0), part("f2", 1), part("f3", 2)];
    const stepInput = (uploads: UploadEntry[], liveTranscripts?: Record<string, string>) =>
      withLiveTranscripts(
        runRequest(contract, { ...choices, uploads: { s1: uploads } }),
        liveTranscripts ?? {}
      ).step_inputs;

    it("goes with its live transcript: of its one file, or of every part of one recording", () => {
      expect(stepInput([part("f1", 0)], { s1: "transcript-1" })).toEqual({
        s1: { file_ids: ["f1"], streamed: true, live_transcript_id: "transcript-1" }
      });
      expect(stepInput(parts, { s1: "transcript-1" })).toEqual({
        s1: {
          file_ids: ["f1", "f2", "f3"],
          single_recording: true,
          streamed: true,
          live_transcript_id: "transcript-1"
        }
      });
    });

    it("is sent as streamed when no live transcript came, so the run says why", () => {
      // The wait ran out, the session never started, or its transcript was not kept.
      expect(stepInput(parts)).toEqual({
        s1: { file_ids: ["f1", "f2", "f3"], single_recording: true, streamed: true }
      });
      // Parts the flow cannot take as one recording go without the transcript.
      const apart = makeContract({
        ...contract,
        transcription: { ...contract.transcription!, single_recording: false }
      });
      expect(
        withLiveTranscripts(runRequest(apart, { ...choices, uploads: { s1: parts } }), { s1: "t" })
          .step_inputs
      ).toEqual({ s1: { file_ids: ["f1", "f2", "f3"], streamed: true } });
    });

    it("takes the live transcript kept with a recording continued after a reload", () => {
      const kept = { id: "tr-kept", parts: 3 };
      const continued = parts.map((entry, index) =>
        part(entry.fileId!, index, { liveTranscript: kept })
      );
      expect(stepInput(continued)?.s1).toMatchObject({
        streamed: true,
        live_transcript_id: "tr-kept"
      });
      // Not every part it stands for is on the form: the run goes without it.
      expect(stepInput(continued.slice(0, 2))?.s1).not.toHaveProperty("live_transcript_id");
      expect(stepInput([...continued.slice(0, 2), part("f3", 2)])?.s1).toEqual({
        file_ids: ["f1", "f2", "f3"],
        single_recording: true,
        streamed: true
      });
    });

    it("leaves picked files, and a recording made without live text, as they are", () => {
      expect(stepInput([done("f1")], { s1: "transcript-1" })).toEqual({
        s1: { file_ids: ["f1"] }
      });
      const plain = parts.map((entry, index) => part(entry.fileId!, index, { streamed: false }));
      expect(stepInput(plain)).toEqual({
        s1: { file_ids: ["f1", "f2", "f3"], single_recording: true }
      });
    });
  });
});

describe("refusalTargets", () => {
  const contract = makeContract({
    form_fields: [field({ name: "ärende" })],
    steps_requiring_input: [makeInput({ step_id: "s1" }), makeInput({ step_id: "s2" })]
  });
  const refusal = (reason: string, context: Record<string, unknown>) =>
    new EneoApiError("Refused", { status: 400, reason, context });

  it("puts a field refusal at its field", () => {
    expect(
      refusalTargets(
        refusal("flow_input_required_field_missing", { field_name: "ärende" }),
        contract
      )
    ).toEqual([{ kind: "field", name: "ärende" }]);
  });

  it("puts a step refusal at each step's files", () => {
    expect(
      refusalTargets(
        refusal("flow_run_required_step_input_missing", { step_ids: ["s2", "s1"] }),
        contract
      )
    ).toEqual([
      { kind: "input", stepId: "s2" },
      { kind: "input", stepId: "s1" }
    ]);
  });

  it("puts what names nothing on the form above it", () => {
    expect(refusalTargets(refusal("flow_run_stale_version", {}), contract)).toEqual([
      { kind: "form" }
    ]);
    expect(
      refusalTargets(refusal("flow_input_invalid_option", { field_name: "borta" }), contract)
    ).toEqual([{ kind: "form" }]);
  });
});
