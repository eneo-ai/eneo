import { describe, expect, it } from "vitest";
import { testTranslator } from "@/test/i18n";
import { makeInput, makeRunStep } from "./run-fixtures";
import { formatSeconds, inputLimitsText, stepInputFiles } from "./run-format";

describe("formatSeconds", () => {
  const t = testTranslator();

  it.each([
    [30, "30 s"],
    [90, "1 min 30 s"],
    [120, "2 min"],
    [3601, "60 min 1 s"]
  ] as const)("keeps the exact audio limit of %i seconds in the picker", (limit, expected) => {
    const input = makeInput({ input_format: "audio", max_duration_seconds: limit });
    expect(inputLimitsText(input, t, "sv")).toContain(expected);
  });

  it("says seconds and minutes, and from an hour hours and minutes without the seconds", () => {
    expect(formatSeconds(45, t)).toBe("45 s");
    expect(formatSeconds(725, t)).toBe("12 min 5 s");
    expect(formatSeconds(3599, t)).toBe("59 min 59 s");
    expect(formatSeconds(13_115, t)).toBe("3 h 38 min");
  });
});

describe("stepInputFiles", () => {
  it("names each file in the order of the ids, and numbers the ones without a name", () => {
    const step = makeRunStep(1, {
      runtime_input_file_ids: ["file-a", "file-b", "file-c"],
      runtime_input_files: [
        { file_id: "file-c", name: "inspelning.m4a", mimetype: "audio/mp4" },
        { file_id: "file-a", name: "underlag.pdf", mimetype: "application/pdf" }
      ]
    });

    expect(stepInputFiles(step)).toEqual([
      { fileId: "file-a", name: "underlag.pdf", typeName: "PDF" },
      { fileId: "file-b", name: null, typeName: null },
      { fileId: "file-c", name: "inspelning.m4a", typeName: "M4A" }
    ]);
  });

  it("keeps a MIME type it has no name for, and reads a backend that names nothing", () => {
    expect(
      stepInputFiles(
        makeRunStep(1, {
          runtime_input_file_ids: ["file-a"],
          runtime_input_files: [{ file_id: "file-a", name: "data", mimetype: "application/x-foo" }]
        })
      )
    ).toEqual([{ fileId: "file-a", name: "data", typeName: "application/x-foo" }]);
    expect(
      stepInputFiles(
        makeRunStep(1, { runtime_input_file_ids: ["file-a"], runtime_input_files: null })
      )
    ).toEqual([{ fileId: "file-a", name: null, typeName: null }]);
  });
});
