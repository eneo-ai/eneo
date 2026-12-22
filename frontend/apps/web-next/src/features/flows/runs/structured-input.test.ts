import { describe, expect, it } from "vitest";
import {
  MAX_JSON_SOURCE_BYTES,
  parseStructuredInput as parse,
  preserveAnswerDigits
} from "./structured-input";

describe("preserveAnswerDigits", () => {
  it("only quotes numbers that cannot round-trip, even after an escaped quote", () => {
    const label = 'Text "10000000000000001" ' + "\\\\".repeat(50000);
    const raw =
      '{"10000000000000001":' +
      JSON.stringify(label) +
      ',"values":[10000000000000000,10000000000000001,-0.10000000000000001,1e-500,1.20e1,2.5]}';
    expect(JSON.parse(preserveAnswerDigits(raw))).toEqual({
      "10000000000000001": label,
      values: [10000000000000000, "10000000000000001", "-0.10000000000000001", "1e-500", 12, 2.5]
    });
  });
});

describe("parseStructuredInput", () => {
  it("accepts objects and lists with nested JSON values", () => {
    for (const raw of [
      "{}",
      "[]",
      ' [null, true, false, {"a":[1.20e1, -0.02, "😃"]}] ',
      '{"__proto__":1,"constructor":2}'
    ]) {
      expect(parse(raw)).toEqual({ value: JSON.parse(raw) });
    }
  });

  it.each(["", " \n\t "])("requires input for %j", (raw) => {
    expect(parse(raw)).toEqual({ problem: "required" });
  });

  it.each(["null", "true", "42", '"{}"'])("rejects scalar %s", (raw) => {
    expect(parse(raw)).toEqual({ problem: "shape" });
  });

  it("returns no part of malformed input", () => {
    expect(parse('{"private": "do not log",}')).toEqual({ problem: "syntax" });
  });

  it.each(["1e400", "-1e-500", "9007199254740992", "-9007199254740993", "0.1234567890123456789"])(
    "rejects a number changed in transport or outside the safe range (%s)",
    (n) => {
      expect(parse('{"a":[' + n + "]}")).toEqual({ problem: "number" });
    }
  );

  it("accepts safe numbers in different notations", () => {
    const raw = "[-0, 0.000e999, 9007199254740991, 1.2300, -0.1E+3, 5e-324]";
    expect(parse(raw)).toEqual({ value: JSON.parse(raw) });
  });

  it.each(['["\\u0000"]', '{"\\u0000":1}', '["\\ud800"]', '{"\\udfff":0}', '["\ud800"]'])(
    "rejects unsupported Unicode in values and keys (%j)",
    (raw) => {
      expect(parse(raw)).toEqual({ problem: "unicode" });
    }
  );

  it("recognizes duplicate decoded keys within the same object only", () => {
    expect(parse('[{"a":1,"\\u0061" \n :2}]')).toEqual({ problem: "duplicate" });
    expect(parse('{"":{},"":2}')).toEqual({ problem: "duplicate" });
    const raw = '[{"a":{"a":1}},{"a":"\\\"a\\\":{[1e400]}","\\ud83d\\ude03":"\\\\u0000"}]';
    expect(parse(raw)).toEqual({ value: JSON.parse(raw) });
  });

  it("allows extra whitespace but bounds the unparsed source", () => {
    const data = { stations: [{ value: 42 }] };
    expect(parse(JSON.stringify(data, null, 2))).toEqual({
      value: data
    });
    expect(parse(" ".repeat(MAX_JSON_SOURCE_BYTES) + "[]")).toEqual({ problem: "source" });
  });

  it("reads a long escaped string within both the source and compact limits", () => {
    const count = 2 * 1024 * 1024;
    const raw = '["' + "\\u0061".repeat(count) + '"]';
    const result = parse(raw);
    expect(result.problem).toBeUndefined();
    expect(result.value).toEqual(["a".repeat(count)]);
  });

  it("bounds the local source in UTF-8 bytes, not character count", () => {
    const raw = '["' + "å".repeat(MAX_JSON_SOURCE_BYTES / 2) + '"]';
    expect(parse(raw)).toEqual({ problem: "source" });
  });

  it("bounds mixed containers before serialization without recursive traversal", () => {
    const nested = (n: number) => '{"a":['.repeat(n) + "]}".repeat(n);
    expect(parse(nested(32)).problem).toBeUndefined();
    expect(parse(nested(33))).toEqual({ problem: "depth" });
    expect(parse(nested(15000))).toEqual({ problem: "depth" });
  });
});
