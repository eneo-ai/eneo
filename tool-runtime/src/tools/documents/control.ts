/** Backend-owned deterministic rendering using the same sandbox engine as MCP. */
import { z } from "zod";
import { ToolError } from "../../errors";
import { chartConfigSchema } from "../charts/config";
import type { ChartRunner } from "../charts/tool";
import { ChartSpecError, chartSpecSchema, validateChartSpec, type ChartSpec } from "../charts/spec";
import type { DocumentImage } from "./ports";
import type { Renderer } from "./tool";
import { MIME_BY_FORMAT } from "./filename";

const MAX_TEMPLATE_BYTES = 5 * 1024 * 1024;
// The document engine places at most eight pictures, and every chart is one.
export const MAX_DOCUMENT_CHARTS = 8;
const CHART_ID = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
// A page shows a chart at about a third of its pixels, so its text is drawn twice as large.
const DOCUMENT_CHART_TEXT_SCALE = 2;
const template = z
  .string()
  .max(Math.ceil(MAX_TEMPLATE_BYTES / 3) * 4)
  .optional();
const count = z.number().int().nonnegative();
const tableBudget = z
  .object({
    blocks: count,
    rows: count,
    columns: count,
    cells: count,
    cell_chars: count,
    text_chars: count,
  })
  .strict();

const requestSchema = z.discriminatedUnion("mode", [
  z
    .object({
      mode: z.literal("render"),
      format: z.enum(["docx", "pdf"]),
      title: z.string().max(200),
      content: z.string().max(1_000_000),
      include_title: z.boolean().default(true),
      language: z.enum(["sv", "en"]).default("sv"),
      template,
      table_budget: tableBudget.optional(),
      // Each chart is drawn here and stands where the content has its ![alt](image:ID) line.
      // The chart itself is checked apart from the request, so a refusal can name the chart.
      charts: z
        .array(
          z
            .object({
              id: z.string().regex(CHART_ID),
              chart: z.unknown(),
              table: z.boolean().default(true),
            })
            .strict(),
        )
        .max(MAX_DOCUMENT_CHARTS)
        .default([]),
    })
    .strict(),
  z
    .object({
      mode: z.literal("fill"),
      format: z.literal("docx"),
      template: z.string().max(Math.ceil(MAX_TEMPLATE_BYTES / 3) * 4),
      values: z.record(z.string().max(200), z.string().max(1_000_000)),
    })
    .strict(),
]);

const LOCALE = { sv: "sv-SE", en: "en-GB" } as const;
const WORDS = {
  sv: { category: "Kategori", series: "Serie" },
  en: { category: "Category", series: "Series" },
} as const;

/** The chart a request holds under `id`, or a refusal that says which chart and why. */
function chartSpec(id: string, value: unknown, maxPoints: number): ChartSpec {
  const parsed = chartSpecSchema.safeParse(value);
  if (!parsed.success) {
    const issue = parsed.error.issues[0];
    const where = issue?.path.length ? ` at ${issue.path.join(".")}` : "";
    const reason = issue?.message ?? "unknown shape";
    throw new ToolError(
      "INVALID_CHART",
      `Chart ${id} is not a valid chart${where}: ${reason}`.slice(0, 300),
    );
  }
  try {
    validateChartSpec(parsed.data, maxPoints);
  } catch (error) {
    if (error instanceof ChartSpecError)
      throw new ToolError("INVALID_CHART", `Chart ${id}: ${error.message}`.slice(0, 300));
    throw error;
  }
  return parsed.data;
}

// Keep each cell on one line. The renderer receives literal data, never Markdown.
const cell = (text: string) => text.replace(/[ \t\n\r\f\v]+/g, " ");

/**
 * The figures of a chart as table rows, so a reader who cannot see the picture gets
 * the same values. Numbers follow the document's language, as they do in the picture.
 */
export function chartTable(spec: ChartSpec, language: "sv" | "en"): string[][] {
  const numbers = new Intl.NumberFormat(LOCALE[language], { maximumFractionDigits: 12 });
  const number = (value: number | null | undefined) =>
    typeof value === "number" ? cell(numbers.format(value)) : "-";
  const named = (name: string) => cell(spec.unit ? `${name} (${spec.unit})` : name);
  const words = WORDS[language];
  const rows: string[][] =
    spec.type === "scatter"
      ? [
          [words.series, cell(spec.x_label ?? "x"), named(spec.y_label ?? "y")],
          ...spec.series.flatMap((series) =>
            series.values.map((value, index) => [
              cell(series.name),
              number(series.x?.[index]),
              number(value),
            ]),
          ),
        ]
      : [
          [
            cell(spec.x_label ?? words.category),
            ...spec.series.map((series) => named(series.name)),
          ],
          ...spec.labels.map((label, index) => [
            cell(label) || "-",
            ...spec.series.map((series) => number(series.values[index])),
          ]),
        ];
  return rows;
}

// The backend has already charged the authored blocks against these limits.
function chargeTable(id: string, rows: string[][], budget: z.infer<typeof tableBudget>) {
  const fail = (metric: string) => {
    throw new ToolError(
      "INVALID_CHART",
      `Chart ${id}: the table exceeds the document limit for ${metric}.`,
    );
  };
  if (--budget.blocks < 0) fail("blocks");
  budget.rows -= rows.length;
  if (budget.rows < 0) fail("table rows");
  for (const row of rows) {
    if (row.length > budget.columns) fail("table columns");
    budget.cells -= row.length;
    if (budget.cells < 0) fail("table cells");
    for (const value of row) {
      const length = Array.from(value).length;
      if (length > budget.cell_chars) fail("cell length");
      budget.text_chars -= length;
      if (budget.text_chars < 0) fail("text length");
    }
  }
}

export function documentControlRenderer(
  render: Renderer,
  maxBytes: number,
  drawChart: ChartRunner,
) {
  return async (input: unknown): Promise<{ buffer: Buffer; mimetype: string }> => {
    const parsed = requestSchema.safeParse(input);
    if (!parsed.success)
      throw new ToolError(
        "INVALID_INPUT",
        "The document request is invalid or exceeds its limits.",
      );
    const request = parsed.data;
    const bytes = request.template ? Buffer.from(request.template, "base64") : undefined;
    if (
      bytes &&
      (bytes.length > MAX_TEMPLATE_BYTES || bytes.toString("base64") !== request.template)
    )
      throw new ToolError("INVALID_TEMPLATE", "The template is invalid or exceeds its size limit.");
    if (
      request.mode === "fill" &&
      (!bytes ||
        Object.keys(request.values).length > 10_000 ||
        Object.values(request.values).reduce((n, value) => n + value.length, 0) > 1_000_000)
    )
      throw new ToolError("INVALID_INPUT", "The template values exceed their limits.");
    const sources: Buffer[] = bytes ? [bytes] : [];
    const images: DocumentImage[] = [];
    if (request.mode === "render" && request.charts.length) {
      if (new Set(request.charts.map((entry) => entry.id)).size !== request.charts.length)
        throw new ToolError("INVALID_INPUT", "Every chart of a document needs an id of its own.");
      // Numbers in the picture follow the document's language, as the table under it does.
      const config = chartConfigSchema.parse({
        number_locale: LOCALE[request.language],
        text_scale: DOCUMENT_CHART_TEXT_SCALE,
      });
      // Every chart is checked before the first is drawn, so a refusal costs no drawing.
      const specs = request.charts.map((entry) =>
        chartSpec(entry.id, entry.chart, config.max_points),
      );
      // Callers without a remaining budget still get the default document ceilings.
      const budget = request.table_budget ?? {
        blocks: 2000,
        rows: 5000,
        columns: 50,
        cells: 50000,
        cell_chars: 20000,
        text_chars: 500000,
      };
      const tables = request.charts.map((entry, index) => {
        if (!entry.table) return undefined;
        const rows = chartTable(specs[index]!, request.language);
        chargeTable(entry.id, rows, budget);
        return rows;
      });
      // One at a time: each drawing is a sandbox child, and a document has few charts.
      for (const [index, entry] of request.charts.entries()) {
        const spec = specs[index]!;
        const drawn = await drawChart({ kind: "render_chart", spec, includeSvg: false, config });
        if (!("png_base64" in drawn))
          throw new ToolError("RENDER_FAILED", "The chart could not be rendered.");
        images.push({ index: sources.length, id: entry.id, table: tables[index] });
        sources.push(Buffer.from(drawn.png_base64, "base64"));
      }
    }
    const document =
      request.mode === "fill"
        ? { kind: "fill" as const, template: { index: 0 }, values: request.values }
        : {
            kind: "markdown" as const,
            title: request.title,
            content: request.content,
            language: request.language,
            includeTitle: request.include_title,
            ...(images.length ? { images } : {}),
            ...(bytes ? { template: { index: 0 } } : {}),
          };
    const result = await render({
      format: request.format,
      document,
      maxBytes,
      organisationName: "",
      ...(sources.length ? { sources } : {}),
    });
    return { buffer: result.buffer, mimetype: MIME_BY_FORMAT[request.format] };
  };
}
