import { describe, expect, test } from "bun:test";
import { Document, Packer, Paragraph } from "docx";
import JSZip from "jszip";
import { createHandler } from "../../src/server";
import { executeChart } from "../../src/tools/charts/execute";
import { chartSpecSchema } from "../../src/tools/charts/spec";
import { chartTable, documentControlRenderer } from "../../src/tools/documents/control";
import { executeRender } from "../../src/tools/documents/execute";
import { fileRenderer } from "../../src/tools/documents/tool";
import { inspectPdf } from "./pdf-inspect";

const token = "private-backend-token".repeat(3);
const renderDocument = documentControlRenderer(
  fileRenderer(executeRender),
  10 * 1024 * 1024,
  executeChart,
);
const handler = createHandler({ token, endpoints: [], maxConcurrency: 2, renderDocument });
const body = {
  mode: "render",
  format: "docx",
  title: "Rapport",
  content: "# Resultat\n\n**Beslut**\n\n| Namn | Antal |\n| --- | --- |\n| Åsa | 3 |",
};
const population = {
  type: "bar",
  title: "Befolkning 2025",
  labels: ["Sundsvall", "Ånge"],
  series: [
    { name: "Kvinnor", values: [49800, 4600] },
    { name: "Män", values: [50100, null] },
  ],
  unit: "st",
};
const withChart = {
  ...body,
  content:
    "# Resultat\n\nFöre diagrammet.\n\n![Befolkning 2025](image:chart1)\n\nEfter diagrammet.",
  charts: [{ id: "chart1", chart: population }],
};
async function wordParts(response: Response) {
  const zip = await JSZip.loadAsync(await response.arrayBuffer());
  return {
    xml: await zip.file("word/document.xml")!.async("string"),
    pictures: Object.keys(zip.files).filter((name) => /^word\/media\/.+/.test(name)),
  };
}
function request(payload: unknown = body, headers: Record<string, string> = {}) {
  return handler(
    new Request("http://runtime/documents/render", {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json", ...headers },
      body: JSON.stringify(payload),
    }),
  );
}

describe("deterministic backend document control", () => {
  test("renders readable structured Word with the native shared engine", async () => {
    const response = await request();
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("no-store");
    const zip = await JSZip.loadAsync(await response.arrayBuffer());
    const xml = await zip.file("word/document.xml")!.async("string");
    expect(xml).toContain("Resultat");
    expect(xml).toContain("Åsa");
    expect(xml).toContain("<w:tbl>");
    expect(xml).toContain("<w:b/>");
  });
  test("renders PDF with title, language and semantic structure", async () => {
    const response = await request({ ...body, format: "pdf", language: "sv" });
    expect(response.status).toBe(200);
    const facts = await inspectPdf(Buffer.from(await response.arrayBuffer()));
    expect(facts.pages).toBeGreaterThan(0);
    expect(facts.structured).toBe(true);
    expect(facts.lang).toBe("sv-SE");
  });
  test("fills a supplied template without a model call", async () => {
    const template = await Packer.toBuffer(
      new Document({ sections: [{ children: [new Paragraph("Kund: {{customer}}")] }] }),
    );
    const response = await request({
      mode: "fill",
      format: "docx",
      template: template.toString("base64"),
      values: { customer: "Åsa & Bo" },
    });
    expect(response.status).toBe(200);
    const zip = await JSZip.loadAsync(await response.arrayBuffer());
    const xml = await zip.file("word/document.xml")!.async("string");
    expect(xml).toContain("Åsa &amp; Bo");
    expect(xml).not.toContain("{{customer}}");
  });
  test("draws a chart where its line stands and writes its figures under it", async () => {
    const response = await request(withChart);
    expect(response.status).toBe(200);
    const { xml, pictures } = await wordParts(response);
    expect(pictures).toHaveLength(1);
    // The line's alt text is the picture's description for a reader who cannot see it.
    expect(xml).toContain('descr="Befolkning 2025"');
    // The figures follow the picture as a table, between the two paragraphs around it.
    const [before, table, after] = [
      xml.indexOf("Före diagrammet."),
      xml.indexOf("Kvinnor (st)"),
      xml.indexOf("Efter diagrammet."),
    ];
    expect(before).toBeGreaterThan(-1);
    expect(table).toBeGreaterThan(before);
    expect(after).toBeGreaterThan(table);
    expect(xml).toContain("49\u00a0800");
  });
  test("leaves the figures out when a chart asks for no table, in Word and PDF", async () => {
    const charts = [{ ...withChart.charts[0], table: false }];
    const word = await wordParts(await request({ ...withChart, charts }));
    expect(word.pictures).toHaveLength(1);
    expect(word.xml).not.toContain("<w:tbl>");
    const pdf = await request({ ...withChart, charts, format: "pdf" });
    expect(pdf.status).toBe(200);
    expect((await inspectPdf(Buffer.from(await pdf.arrayBuffer()))).structured).toBe(true);
  });
  test("refuses a chart that cannot be drawn and names it", async () => {
    for (const chart of [
      { ...population, labels: ["Sundsvall"] },
      { ...population, type: "radar" },
      { ...population, type: "pie" },
      "not a chart",
    ]) {
      const response = await request({ ...withChart, charts: [{ id: "chart1", chart }] });
      expect(response.status).toBe(422);
      const failure = (await response.json()) as { code: string; message: string };
      expect(failure.code).toBe("INVALID_CHART");
      expect(failure.message).toContain("chart1");
    }
  });
  test("refuses charts the content does not place, repeated ids and more than eight", async () => {
    const chart = withChart.charts[0]!;
    for (const invalid of [
      { ...withChart, content: "# Resultat" },
      { ...withChart, charts: [chart, chart] },
      { ...withChart, charts: Array.from({ length: 9 }, (_, n) => ({ ...chart, id: `c${n}` })) },
      { ...withChart, charts: [{ ...chart, id: "1 chart" }] },
    ])
      expect((await request(invalid)).status).toBe(422);
  });
  test("writes a chart's figures as a table in the document's language", () => {
    const bars = chartSpecSchema.parse({ ...population, x_label: "Kommun" });
    expect(chartTable(bars, "sv")).toEqual([
      ["Kommun", "Kvinnor (st)", "Män (st)"],
      ["Sundsvall", "49\u00a0800", "50\u00a0100"],
      ["Ånge", "4\u00a0600", "-"],
    ]);
    const scatter = chartSpecSchema.parse({
      type: "scatter",
      series: [{ name: "A|B *", values: [1.5, 2], x: [10, 20] }],
    });
    expect(chartTable(scatter, "en")).toEqual([
      ["Series", "x", "y"],
      ["A|B *", "10", "1.5"],
      ["A|B *", "20", "2"],
    ]);
  });
  test("a code example cannot capture a chart table", async () => {
    const content = ["~~~", "![Example](image:chart1)", "~~~", "", withChart.content].join("\n");
    const { xml } = await wordParts(await request({ ...withChart, content }));
    expect(xml).toContain("![Example](image:chart1)");
    expect(xml.indexOf("<w:tbl>")).toBeGreaterThan(xml.indexOf("<w:drawing>"));
    expect(xml).not.toContain("| Kategori");
  });
  test("charges all tables before drawing the first chart", async () => {
    let calls = 0;
    const render = documentControlRenderer(fileRenderer(executeRender), 1024, async (job) => {
      calls++;
      return executeChart(job);
    });
    const data = {
      ...withChart,
      content: withChart.content + "\n\n![Second](image:chart2)",
      charts: [...withChart.charts, { id: "chart2", chart: population }],
    };
    const limits = { blocks: 2, rows: 6, columns: 3, cells: 18, cell_chars: 50, text_chars: 500 };
    for (const key of Object.keys(limits) as (keyof typeof limits)[]) {
      const remaining = {
        ...limits,
        [key]: key === "cell_chars" || key === "text_chars" ? 1 : limits[key] - 1,
      };
      await expect(render({ ...data, table_budget: remaining })).rejects.toThrow("document limit");
    }
    const points = Array.from({ length: 2000 }, (_, i) => i);
    const scatter = { type: "scatter", series: [{ name: "A", values: points, x: points }] };
    const charts = ["a", "b", "c"].map((id) => ({ id, chart: scatter }));
    const content = charts.map(({ id }) => `![A](image:${id})`).join("\n\n");
    await expect(render({ ...body, content, charts })).rejects.toThrow("table rows");
    expect(calls).toBe(0);
  });
  test("requires the backend bearer and refuses browser-origin calls", async () => {
    expect((await request(body, { authorization: "Bearer wrong" })).status).toBe(401);
    expect((await request(body, { origin: "https://eneo.example" })).status).toBe(403);
  });
  test("refuses paths, URLs, oversized content and noncanonical templates", async () => {
    for (const invalid of [
      { ...body, template: "http://internal/secret" },
      { ...body, template: "eA==\n" },
      { ...body, path: "/etc/passwd" },
      { ...body, content: "x".repeat(1_000_001) },
      { mode: "fill", format: "pdf", template: "eA==", values: {} },
    ])
      expect((await request(invalid)).status).toBe(422);
  });
});
