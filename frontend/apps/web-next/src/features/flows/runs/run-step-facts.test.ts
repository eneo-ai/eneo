import { describe, expect, it } from "vitest";
import {
  mappedSpeakerNames,
  rejectedOutput,
  runtimeInputSummary,
  sectionReading,
  speakerMapping,
  stepInputRest,
  templateProvenance,
  transcriptionFacts,
  withGivenNames
} from "./run-step-facts";

describe("sectionReading", () => {
  it("places each part in the material, in percent", () => {
    expect(
      sectionReading({
        section_manifest: {
          character_length: 200,
          sections: [
            { core: { start_char: 0, end_char: 50 } },
            { core: { start_char: 50, end_char: 200 } }
          ]
        }
      })
    ).toEqual({
      ranges: [
        { from: 0, to: 25 },
        { from: 25, to: 100 }
      ],
      result: null
    });
  });

  it("tells a result kept per part from one summarized, by the entries it holds", () => {
    const manifest = {
      character_length: 300,
      sections: [0, 100, 200].map((start) => ({
        core: { start_char: start, end_char: start + 100 }
      }))
    };
    const read = (structured: unknown) =>
      sectionReading({ section_manifest: manifest, structured })?.result;
    expect(read({ items: [{ a: 1 }, { a: 2 }, { a: 3 }] })).toBe("per_part");
    expect(read({ items: [{ a: 6 }] })).toBe("one");
    // Entries that match neither, or a result without one list, say nothing.
    expect(read({ items: [{ a: 1 }, { a: 2 }] })).toBeNull();
    expect(read({ items: [], note: "x" })).toBeNull();
    expect(read(undefined)).toBeNull();
  });

  it("reads a malformed manifest as nothing", () => {
    expect(sectionReading({ section_manifest: { character_length: 0, sections: [] } })).toBeNull();
    expect(
      sectionReading({ section_manifest: { character_length: 10, sections: [{ core: {} }] } })
    ).toBeNull();
    expect(sectionReading({ text: "kort" })).toBeNull();
  });
});

describe("rejectedOutput", () => {
  it("decodes an answer stored as escaped JSON, else keeps its text", () => {
    expect(rejectedOutput({ rejected_output: '{"svar": 1}' })).toEqual({ value: { svar: 1 } });
    expect(rejectedOutput({ rejected_output: "inte json" })).toEqual({ value: "inte json" });
    expect(rejectedOutput({ text: "ok" })).toBeNull();
  });
});

describe("templateProvenance", () => {
  it("names the template a step filled and its version", () => {
    expect(
      templateProvenance({
        template_provenance: {
          template_name: " Beslutsmall ",
          published_flow_version: 4,
          template_asset_id: "asset-1",
          checksum: "abc"
        }
      })
    ).toEqual({
      name: "Beslutsmall",
      version: 4,
      assetId: "asset-1",
      fileId: null,
      checksum: "abc"
    });
    expect(templateProvenance({ template_provenance: { template_name: " " } })).toBeNull();
  });
});

describe("runtimeInputSummary", () => {
  it("keeps the transcript size for audio and omits the assembled length for documents", () => {
    const summary = (input_format?: string) =>
      runtimeInputSummary({
        input_payload_json: { runtime_input: { extracted_text_length: 63, input_format } },
        runtime_input_file_ids: ["file-1"]
      });
    expect(summary("audio")?.extractedTextLength).toBe(63);
    for (const format of ["file", "document", undefined]) {
      expect(summary(format)?.extractedTextLength).toBeNull();
    }
    expect(runtimeInputSummary({ input_payload_json: {}, runtime_input_file_ids: [] })).toBeNull();
  });

  it("does not count missing or conflicting evidence as a document without text", () => {
    const file = { file_id: "file-1", name: "avtal.pdf", mimetype: "application/pdf" };
    expect(
      runtimeInputSummary({
        runtime_input_file_ids: ["file-1", "file-2", "file-3"],
        runtime_input_files: [
          { ...file, has_text: true },
          { ...file, has_text: false },
          { ...file, file_id: "file-2", has_text: null },
          { ...file, file_id: "other", has_text: true }
        ]
      })
    ).toMatchObject({
      fileCount: 3,
      files: [{ hasText: undefined }, { hasText: undefined }, { hasText: undefined }],
      documentsWithText: null
    });
  });

  it("keeps a known document's result when another is unknown, without claiming a total", () => {
    const summary = runtimeInputSummary({
      runtime_input_file_ids: ["a", "b"],
      runtime_input_files: [
        { file_id: "a", name: "avtal.pdf", mimetype: "application/pdf", has_text: true },
        { file_id: "b", name: "kopia.pdf", mimetype: "application/pdf", has_text: null }
      ]
    });
    expect(summary?.files.map((file) => file.hasText)).toEqual([true, undefined]);
    expect(summary?.documentsWithText).toBeNull();
  });

  it("does not restore historical files or their text status after removal", () => {
    const result = {
      input_payload_json: {
        runtime_input: {
          input_format: "document",
          file_ids: ["gone", "kept"],
          files: [{ id: "kept", has_text: false }]
        }
      },
      runtime_input_file_ids: ["kept"],
      runtime_input_files: [
        { file_id: "gone", name: "removed.pdf", mimetype: "application/pdf", has_text: true }
      ]
    };
    expect(
      runtimeInputSummary({ ...result, runtime_input_file_removal_status: "partial" })
    ).toMatchObject({
      fileCount: 1,
      files: [{ fileId: "kept", name: null, hasText: undefined }],
      documentsWithText: null
    });
    expect(
      runtimeInputSummary({ ...result, runtime_input_file_removal_status: "complete" })
    ).toMatchObject({ fileCount: 0, files: [], documentsWithText: null });
  });
});

describe("transcriptionFacts", () => {
  it("reads how a step transcribed its audio", () => {
    expect(
      transcriptionFacts({
        input_payload_json: {
          transcription: {
            files_count: 2,
            language: "sv",
            elapsed_ms: 65_000,
            model: "speech-large",
            speaker_service: "Talartjänst",
            transcript_bytes: 2048,
            estimated_tokens: 512,
            diarization: "external",
            diarization_elapsed_ms: 4000,
            alignment: "forced"
          }
        }
      })
    ).toEqual({
      files: 2,
      language: "sv",
      elapsedMs: 65_000,
      model: "speech-large",
      speakerService: "Talartjänst",
      transcriptBytes: 2048,
      estimatedTokens: 512,
      speakers: "labelled",
      speakersElapsedMs: 4000
    });
  });

  it("says when speakers were labelled per passage or skipped, and counts the files it read", () => {
    const facts = (transcription: Record<string, unknown>) =>
      transcriptionFacts({ input_payload_json: { transcription } });
    expect(facts({ diarization: "external", alignment: "segment_only" })?.speakers).toBe(
      "reduced_precision"
    );
    expect(facts({ diarization: "skipped:no_text" })?.speakers).toBe("skipped");
    expect(facts({ diarization: null })?.speakers).toBeNull();
    expect(facts({ file_ids: ["a", "b", "c"] })?.files).toBe(3);
    expect(transcriptionFacts({ input_payload_json: { text: "x" } })).toBeNull();
  });
});

describe("speakerMapping", () => {
  const payload = {
    speaker_mapping: {
      source_step_id: "step-1",
      inventory: [{ label: "SPEAKER_00" }, { label: "SPEAKER_01" }, { label: 3 }]
    },
    structured: {
      speakers: [
        {
          label: "SPEAKER_00",
          name: "Anna Lind",
          confidence: "high",
          evidence: "Hälsar som Anna."
        },
        { label: "SPEAKER_01", name: null, confidence: "unsure" }
      ]
    }
  };

  it("names each diarized speaker as the step proposed", () => {
    expect(speakerMapping(payload)).toEqual({
      sourceStepId: "step-1",
      rows: [
        {
          label: "SPEAKER_00",
          name: "Anna Lind",
          confidence: "high",
          evidence: "Hälsar som Anna."
        },
        { label: "SPEAKER_01", name: null, confidence: "low", evidence: "" }
      ]
    });
  });

  it("is no mapping without the step's inventory", () => {
    expect(speakerMapping({ structured: payload.structured })).toBeNull();
  });

  it("puts a name a person gave over the step's, as certain, and a cleared one as unknown", () => {
    const rows = speakerMapping(payload)!.rows;
    expect(withGivenNames(rows, { SPEAKER_01: "Bo Ek" })[1]).toEqual({
      label: "SPEAKER_01",
      name: "Bo Ek",
      confidence: "high",
      evidence: ""
    });
    expect(withGivenNames(rows, { SPEAKER_00: null })[0]).toMatchObject({
      name: null,
      confidence: "low"
    });
    // A name kept as the step gave it keeps the step's evidence.
    expect(withGivenNames(rows, { SPEAKER_00: "Anna Lind" })[0]).toEqual(rows[0]);
  });

  it("gives a transcription step's speakers the names its mapping step gave, and only those", () => {
    const steps = [{ output_payload_json: { text: "Hej." } }, { output_payload_json: payload }];
    expect(mappedSpeakerNames(steps, "step-1")).toEqual({ SPEAKER_00: "Anna Lind" });
    expect(mappedSpeakerNames(steps, "step-2")).toEqual({});
  });
});

describe("stepInputRest", () => {
  const transcript = "[00:00:00 - 00:00:07] SPEAKER_00: Välkomna.";

  it("leaves out how the step transcribed, what it searched, and the transcript it gave back", () => {
    expect(
      stepInputRest({
        input_payload_json: {
          text: transcript,
          text_truncated: false,
          source_text: transcript,
          source_text_truncated: false,
          transcription: { file_ids: ["audio-1"], language: "sv" },
          rag: { status: "skipped_transcribe_only" },
          runtime_input: { file_ids: ["audio-1"], input_format: "audio" },
          input_source: "flow_input"
        },
        output_payload_json: { text: transcript }
      })
    ).toEqual({
      runtime_input: { file_ids: ["audio-1"], input_format: "audio" },
      input_source: "flow_input"
    });
  });

  it("keeps the text a step got when it gave back something else", () => {
    const input = { text: "Ärendet gäller bygglov.", text_truncated: false };
    expect(
      stepInputRest({ input_payload_json: input, output_payload_json: { text: "Beviljas." } })
    ).toEqual(input);
  });

  it("is nothing when nothing else is left", () => {
    expect(
      stepInputRest({
        input_payload_json: { transcription: {}, rag: {} },
        output_payload_json: null
      })
    ).toBeNull();
    expect(stepInputRest({ input_payload_json: null, output_payload_json: null })).toBeNull();
  });
});
