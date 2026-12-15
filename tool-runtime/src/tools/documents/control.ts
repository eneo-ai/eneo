/** Backend-owned deterministic rendering using the same sandbox engine as MCP. */
import { z } from "zod";
import { ToolError } from "../../errors";
import { chartConfigSchema } from "../charts/config";
import type { ChartRunner } from "../charts/tool";
import {
  ChartSpecError,
  chartSpecSchema,
  validateChartSpec,
  type ChartSpec,
} from "../charts/spec";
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

// A label is data: what Markdown reads as syntax inside a table cell stays text, and a cell
// stays one line. Only those characters are escaped, since each escape starts a new run of
// text in the document. A no-break space is kept: it holds a number's digit groups together.
const cell = (text: string) =>
  text.replace(/[ \t\n\r\f\v]+/g, " ").replace(/([\\`*_[\]<~|&])/g, "\\$1");

/**
 * The figures of a chart as a Markdown table, so a reader who cannot see the picture gets
 * the same values. Numbers follow the document's language, as they do in the picture.
 */
export function chartTable(spec: ChartSpec, language: "sv" | "en"): string {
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
  const line = (cells: string[]) => `| ${cells.join(" | ")} |`;
  return [line(rows[0]!), line(rows[0]!.map(() => "---")), ...rows.slice(1).map(line)].join("\n");
}

/** The content with `table` as a block of its own after the line that places chart `id`. */
function withTableAfter(content: string, id: string, table: string): string {
  const placed = new RegExp(`^!\\[[^\\]\\n]*\\]\\(image:${id}\\)[ \\t]*$`, "m");
  return content.replace(placed, (line) => `${line}\n\n${table}\n`);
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
    let content = request.mode === "render" ? request.content : "";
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
      // One at a time: each drawing is a sandbox child, and a document has few charts.
      for (const [index, entry] of request.charts.entries()) {
        const spec = specs[index]!;
        const drawn = await drawChart({ kind: "render_chart", spec, includeSvg: false, config });
        if (!("png_base64" in drawn))
          throw new ToolError("RENDER_FAILED", "The chart could not be rendered.");
        images.push({ index: sources.length, id: entry.id });
        sources.push(Buffer.from(drawn.png_base64, "base64"));
        if (entry.table)
          content = withTableAfter(content, entry.id, chartTable(spec, request.language));
      }
    }
    const document =
      request.mode === "fill"
        ? { kind: "fill" as const, template: { index: 0 }, values: request.values }
        : {
            kind: "markdown" as const,
            title: request.title,
            content,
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
