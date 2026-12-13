import { describe, expect, it } from "vitest";
import { flowSketch } from "./flow-sketch";

const t = (key: string, values?: Record<string, string | number>) =>
  values ? key + " " + values.order : key;
const block = (rows: string) => "```flow\n" + rows + "\n```";
const first = "1. Läs ansökan <- 0";

describe("flowSketch", () => {
  it("preserves the preceding answer and draws only explicit reads, without a delivery", () => {
    const before = "## Förslag\n\nLäs `ansökan` först.\n\n";
    const text = before + block(first + "\n2. Kontrollera <- 1\n3. Skriv utkast <- 1,2");
    expect(flowSketch(text, t)).toEqual({
      before,
      diagram: {
        title: "flows_sketch_title",
        description: "flows_sketch_description",
        nodes: [
          { id: "material", kind: "source", lines: ["flows_read_flow_input"] },
          {
            id: "s1",
            kind: "step",
            order: 1,
            lines: ["flows_step_label_unnamed 1", "Läs ansökan"]
          },
          {
            id: "s2",
            kind: "step",
            order: 2,
            lines: ["flows_step_label_unnamed 2", "Kontrollera"]
          },
          {
            id: "s3",
            kind: "step",
            order: 3,
            lines: ["flows_step_label_unnamed 3", "Skriv utkast"]
          }
        ],
        edges: [
          { source: "material", target: "s1" },
          { source: "s1", target: "s2" },
          { source: "s1", target: "s3" },
          { source: "s2", target: "s3" }
        ]
      }
    });
  });

  it("accepts CRLF and leaves the original line breaks outside the sketch untouched", () => {
    const text = ("Förslag\n" + block(first + "\n2. Jämför <- 0, 1") + "\n").replaceAll(
      "\n",
      "\r\n"
    );
    const result = flowSketch(text, t);
    expect(result?.before).toBe("Förslag\r\n");
    expect(result?.diagram.edges).toHaveLength(3);
  });

  it.each([
    first,
    "```flow\n" + first,
    "```flow\n" + first + "\n``",
    block(""),
    block(first) + "\nKvar",
    block(first) + "\n" + block(first),
    "```json\n{}\n```\n" + block(first),
    "````markdown\n" + block(first),
    "~~~md\n" + block(first),
    "<pre>\n" + block(first),
    "<!--\n" + block(first),
    "    " + block(first),
    "> " + block(first),
    "text" + block(first),
    block(first).replace("flow", "FLOW"),
    block(first).replace("flow", "flow extra"),
    block(first) + "`"
  ])("keeps an ambiguous or incomplete block as ordinary text (%#)", (text) => {
    expect(flowSketch(text, t)).toBeNull();
  });

  it.each([
    "0. Start <- 0",
    "01. Start <- 0",
    "1. Start <- 1",
    first + "\n1. Andra <- 0",
    first + "\n3. Andra <- 1",
    first + "\n2. Läs ansökan <- 1",
    first + "\n2. LÄS  ANSÖKAN <- 1",
    first + "\n2. Kontroll <- 1,1",
    first + "\n2. Kontroll <- 0,0",
    first + "\n2. Kontroll <- 1,3",
    first + "\n2. Kontroll <- 1,01",
    first + "\n2. Kontroll <- -1",
    first + "\n2. Kontroll <- 1,",
    first + "\n2. Kontroll",
    first + "\n\n2. Kontroll <- 1"
  ])("rejects malformed, repeated or unknown steps and sources (%#)", (rows) => {
    expect(flowSketch(block(rows), t)).toBeNull();
  });

  it.each([
    "",
    " ",
    "[Läs](https://example.test)",
    "Hämta www.example.test",
    "Läs <b>text</b>",
    "Skriv **nu**",
    "Öppna {{step_1.output.text}}",
    "Läs\tansökan",
    "Läs\u202eansökan",
    "Läs\u0000ansökan",
    "Läs\u200bansökan",
    "Läs\u034fansökan",
    "Steg 12345678-9abc-4def-8123-456789abcdef",
    "Läs 123456789abc4def8123456789abcdef",
    "step-1",
    "s1",
    "Ö".repeat(65)
  ])("rejects non-plain step labels (%#)", (name) => {
    expect(flowSketch(block("1. " + name + " <- 0"), t)).toBeNull();
  });

  it("accepts 20 steps and 64 characters, falling back on the next step", () => {
    const rows = Array.from({ length: 20 }, (_, i) => `${i + 1}. Steg ${i + 1} <- ${i}`);
    rows[0] = "1. " + "Ö".repeat(64) + " <- 0";
    expect(flowSketch(block(rows.join("\n")), t)?.diagram.nodes).toHaveLength(21);
    expect(flowSketch(block(rows.join("\n") + "\n21. Sist <- 20"), t)).toBeNull();
  });

  it("counts incoming material towards the 50 edge limit", () => {
    const rows = Array.from({ length: 10 }, (_, i) => {
      const reads = Array.from({ length: i === 9 ? 5 : i + 1 }, (_, j) => j);
      return `${i + 1}. Steg ${i + 1} <- ${reads.join(",")}`;
    }).join("\n");
    expect(flowSketch(block(rows), t)?.diagram.edges).toHaveLength(50);
    expect(flowSketch(block(rows + ",5"), t)).toBeNull();
  });
});
