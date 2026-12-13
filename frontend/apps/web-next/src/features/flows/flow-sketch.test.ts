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

  it("keeps optional explanations separate from labels and reads", () => {
    const sv = "Markera beslut som behöver granskas.";
    const en = "Is anything missing? Ask the case officer.";
    const rows = [first, `2. Granska <- 1 | ${sv}`, `3. Review <- 0, 2 | ${en}`];
    const text = block(rows.join("\n")).replaceAll("\n", "\r\n");
    const { diagram } = flowSketch(text, t)!;
    expect(diagram.nodes[1]).not.toHaveProperty("explanation");
    expect(diagram.nodes[2]).toEqual({
      id: "s2",
      kind: "step",
      order: 2,
      lines: ["flows_step_label_unnamed 2", "Granska"],
      explanation: sv
    });
    expect(diagram.nodes[3]?.explanation).toBe(en);
    expect(diagram.edges).toHaveLength(4);
  });

  it.each([
    " | ",
    "| saknat mellanslag",
    " |saknat mellanslag",
    " | Första | Andra",
    " | Dold|delare",
    " | ```"
  ])("falls back on an ambiguous separator (%#)", (suffix) => {
    expect(flowSketch("Plan\n" + block(first + "\n2. Granska <- 1" + suffix), t)).toBeNull();
  });

  it.each(["Kontrollerar t.ex. datum.", "Checks e.g. dates."])(
    "keeps abbreviations in %s",
    (text) => {
      expect(flowSketch(block(first + " | " + text), t)?.diagram.nodes[1]?.explanation).toBe(text);
    }
  );

  it.each([
    " |  Extra mellanslag",
    " | Extra mellanslag ",
    " | Se s12.",
    " | Se assistant-private.",
    " | Läs 12345678-9abc-4def-8123-456789abcdef.",
    " | Läs 123456789abc4def8123456789abcdef.",
    " | Läs\u202eansökan.",
    " | Läs\u200bansökan.",
    " | Läs\u034fansökan.",
    " | Läs\tansökan.",
    " | Läs <b>nu</b>.",
    " | Skriv **nu**.",
    " | [Läs](https://example.test)",
    " | Gå till https://example.test.",
    " | Hämta från exempel.se.",
    " | Kontakta handläggare@example.test.",
    " | Läs 127.0.0.1.",
    " | Öppna {{step_1.output.text}}.",
    " | Kör `kod`.",
    " | Kör alert(1).",
    " | " + "Ö".repeat(121)
  ])(
    "keeps validated reads but replaces an unsupported explanation with a notice (%#)",
    (suffix) => {
      const result = flowSketch(
        "Plan\n" + block(first + " | Läs allt.\n2. Granska <- 1" + suffix),
        t
      )!;
      expect(result.before).toBe("Plan\n");
      expect(result.diagram.nodes[1]?.explanation).toBe("Läs allt.");
      expect(result.diagram.nodes[2]?.explanation).toBe("flows_diagram_explanation_omitted");
      expect(result.diagram.edges[1]).toEqual({ source: "s1", target: "s2" });
    }
  );

  it("fits 20 full Unicode rows and 50 reads without raising the budget for ordinary blocks", () => {
    const letter = "𐐀";
    const rows = Array.from({ length: 20 }, (_, i) => {
      const name = letter.repeat(63) + String.fromCharCode(65 + i);
      const reads = i < 10 ? "0" : "0, 1, 2, 3";
      return `${i + 1}. ${name} <- ${reads} | ${letter.repeat(120)}`;
    });
    const text = block(rows.join("\n")).replaceAll("\n", "\r\n");
    expect(flowSketch(text, t)?.diagram.edges).toHaveLength(50);
    expect(flowSketch(block(first).padEnd(4097), t)).toBeNull();
    expect(flowSketch(text.padEnd(7801), t)).toBeNull();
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
