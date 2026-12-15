/**
 * The charts of a step's text. A document step writes a chart as a fenced
 * block marked `chart` whose body is one JSON object (the core's
 * `document_rendering/chart_blocks.py`, the tool runtime's `charts/spec.ts`).
 * The document gets a picture of it; the run page reads the same block.
 */
import { isJsonObject } from "../editor/step-types";

export type RunChartSpec = {
  type: "bar" | "line" | "pie" | "scatter";
  title: string | null;
  labels: string[];
  series: { name: string; values: (number | null)[]; x: number[] }[];
  xLabel: string | null;
  yLabel: string | null;
  unit: string | null;
  stacked: boolean;
  /** Whether the document writes the chart's figures under it. */
  table: boolean;
};

export type TextPart = { kind: "text"; text: string } | { kind: "chart"; chart: RunChartSpec };

const TYPES: readonly unknown[] = ["bar", "line", "pie", "scatter"];
const MAX_SERIES = 8;
/** A browser draws every point; the document's own limit is as high. */
const MAX_POINTS = 2000;

const textOr = (value: unknown) => (typeof value === "string" && value.trim() ? value : null);
const isNumber = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

/** The chart a block holds, or null for one that cannot be drawn: it stays code. */
export function readChart(source: string): RunChartSpec | null {
  let value: unknown;
  try {
    value = JSON.parse(source);
  } catch {
    return null;
  }
  if (!isJsonObject(value) || !TYPES.includes(value.type) || !Array.isArray(value.series)) {
    return null;
  }
  const type = value.type as RunChartSpec["type"];
  const labels = Array.isArray(value.labels) ? value.labels : [];
  if (!labels.every((label) => typeof label === "string")) return null;
  const series: RunChartSpec["series"] = [];
  let points = 0;
  for (const item of value.series as unknown[]) {
    if (!isJsonObject(item) || typeof item.name !== "string" || !Array.isArray(item.values)) {
      return null;
    }
    const values: unknown[] = item.values;
    const x: unknown[] = Array.isArray(item.x) ? item.x : [];
    if (!values.every((entry) => entry === null || isNumber(entry)) || !x.every(isNumber)) {
      return null;
    }
    if (values.length !== (type === "scatter" ? x.length : labels.length)) return null;
    points += values.length;
    series.push({ name: item.name, values: values as (number | null)[], x: x as number[] });
  }
  if (series.length === 0 || series.length > MAX_SERIES || points === 0 || points > MAX_POINTS) {
    return null;
  }
  if (type === "pie" && series.length !== 1) return null;
  return {
    type,
    title: textOr(value.title),
    labels,
    series,
    xLabel: textOr(value.x_label),
    yLabel: textOr(value.y_label),
    unit: textOr(value.unit),
    stacked: type === "bar" && value.stacked === true,
    table: value.table !== false
  };
}

const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;

/**
 * A text as its Markdown and its charts, in order. Only a closed block on the
 * text's own level is a chart: one shown inside another block is code, and a
 * block cut short with the text has no chart to draw.
 */
export function textParts(text: string): TextPart[] {
  const parts: TextPart[] = [];
  let written: string[] = [];
  let block: { fence: string; isChart: boolean; lines: string[] } | null = null;
  const flush = () => {
    const markdown = written.join("\n");
    if (markdown.trim()) parts.push({ kind: "text", text: markdown });
    written = [];
  };
  for (const line of text.split("\n")) {
    const match = FENCE.exec(line.trimEnd());
    const fence = match?.[1] ?? "";
    const info = match?.[2]?.trim() ?? "";
    if (!block) {
      if (fence) block = { fence, isChart: info === "chart", lines: [line] };
      else written.push(line);
      continue;
    }
    block.lines.push(line);
    const closes = fence.startsWith(block.fence) && info === "";
    if (!closes) continue;
    const chart = block.isChart ? readChart(block.lines.slice(1, -1).join("\n")) : null;
    if (chart) {
      flush();
      parts.push({ kind: "chart", chart });
    } else {
      written.push(...block.lines);
    }
    block = null;
  }
  if (block) written.push(...block.lines);
  flush();
  return parts;
}
