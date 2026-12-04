import { describe, expect, it } from "vitest";
import { resolveInrefs, stripInrefs, trimPartialInref } from "./inref";

const positions = new Map([
  ["a5477f85", 0],
  ["b3291cc0", 1]
]);
const sourceIndex = (id: string) => positions.get(id);

describe("resolveInrefs", () => {
  it("rewrites tags to private 1-based markers by id prefix", () => {
    expect(
      resolveInrefs('Fakta.<inref id="b3291cc0"/> Mer.<inref id="a5477f85"/>', sourceIndex)
    ).toBe("Fakta.\uE0002\uE001 Mer.\uE0001\uE001");
  });

  it("drops tags that match no source", () => {
    expect(resolveInrefs('Fakta.<inref id="deadbeef"/>', sourceIndex)).toBe("Fakta.");
  });

  it("tolerates spacing and paired-close variants", () => {
    expect(
      resolveInrefs('X <inref id="a5477f85" /> Y <inref id="b3291cc0"></inref>', sourceIndex)
    ).toBe("X \uE0001\uE001 Y \uE0002\uE001");
  });

  it("leaves text without tags untouched", () => {
    const text = "5 < 6 and [1] stays";
    expect(resolveInrefs(text, sourceIndex)).toBe(text);
  });

  it("never converts raw numeric brackets in the model's answer", () => {
    expect(resolveInrefs('Text [1] [3]<inref id="a5477f85"/>', sourceIndex)).toBe(
      "Text [1] [3]\uE0001\uE001"
    );
  });

  it("waits for a complete tag before numbering it", () => {
    expect(resolveInrefs('Fakta.<inref id="a5477f85">', sourceIndex)).toBe(
      'Fakta.<inref id="a5477f85">'
    );
  });
});

describe("stripInrefs", () => {
  it("removes tags without replacement", () => {
    expect(stripInrefs('Fakta.<inref id="a5477f85"/> Mer.')).toBe("Fakta. Mer.");
  });

  it("also removes an open tag that is not safe to render as a citation", () => {
    expect(stripInrefs('Fakta.<inref id="a5477f85"> Mer.')).toBe("Fakta. Mer.");
  });
});

describe("trimPartialInref", () => {
  it("hides an incomplete trailing tag", () => {
    expect(trimPartialInref("Svar <in")).toBe("Svar ");
    expect(trimPartialInref('Svar <inref id="a54')).toBe("Svar ");
    expect(trimPartialInref('Svar <inref id="a5477f85">')).toBe("Svar ");
  });

  it("keeps complete tags and ordinary angle brackets", () => {
    expect(trimPartialInref('Svar <inref id="a5477f85"/>')).toBe('Svar <inref id="a5477f85"/>');
    expect(trimPartialInref("5 < 6")).toBe("5 < 6");
  });
});
