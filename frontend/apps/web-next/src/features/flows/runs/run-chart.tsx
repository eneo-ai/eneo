import { Text } from "@astryxdesign/core/Text";
import { useId, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import { useFormatter, useTranslations } from "use-intl";
import { LazyCollapsible } from "@/components/astryx/collapsible";
import { Table } from "@/components/astryx/table";
import type { RunChartSpec } from "./run-chart-spec";

/** The theme's categorical colours, then its other hues: a chart has at most eight series. */
const COLORS = [
  "var(--chart-1)",
  "var(--chart-2)",
  "var(--chart-3)",
  "var(--chart-4)",
  "var(--chart-5)",
  "var(--color-text-green)",
  "var(--color-text-red)",
  "var(--color-text-yellow)"
];
const color = (index: number) => COLORS[index % COLORS.length];

const TICK = { fill: "var(--muted-foreground)", fontSize: 12 };
const AXIS = { tick: TICK, tickLine: false, axisLine: false } as const;
const MARGIN = { top: 8, right: 8, left: 8, bottom: 8 };

type TableRow = { id: string } & Record<string, string>;

/** The chart's figures as the document writes them: a row per label, or per point. */
function useFigures(chart: RunChartSpec) {
  const t = useTranslations();
  const format = useFormatter();
  const number = (value: number | null | undefined) =>
    value == null ? "–" : format.number(value, { maximumFractionDigits: 12 });
  const named = (name: string) => (chart.unit ? `${name} (${chart.unit})` : name);
  const text = (key: string, header: string) => ({
    key,
    header,
    renderCell: (row: TableRow) => row[key]
  });
  const figure = (key: string, header: string) => ({ ...text(key, header), align: "end" as const });
  if (chart.type === "scatter") {
    return {
      columns: [
        text("name", t("flow_runs_chart_series")),
        figure("x", chart.xLabel ?? "x"),
        figure("y", named(chart.yLabel ?? "y"))
      ],
      rows: chart.series.flatMap((series, at) =>
        series.values.map((value, index): TableRow => ({
          id: `${at}-${index}`,
          name: series.name,
          x: number(series.x[index]),
          y: number(value)
        }))
      )
    };
  }
  return {
    columns: [
      text("label", chart.xLabel ?? t("flow_runs_chart_category")),
      ...chart.series.map((series, at) => figure(`s${at}`, named(series.name)))
    ],
    rows: chart.labels.map((label, index): TableRow => ({
      id: String(index),
      label: label || "–",
      ...Object.fromEntries(
        chart.series.map((series, at) => [`s${at}`, number(series.values[index])])
      )
    }))
  };
}

function Plot({ chart }: { chart: RunChartSpec }) {
  const format = useFormatter();
  const value = (entry: unknown) => {
    const shown = format.number(Number(entry), { maximumFractionDigits: 12 });
    return chart.unit ? `${shown} ${chart.unit}` : shown;
  };
  const tick = (entry: number) => format.number(entry);
  const tooltip = (
    <Tooltip
      // Recharts' own hover mark is a light grey that glares in dark mode.
      cursor={
        chart.type === "bar"
          ? { fill: "var(--accent)", stroke: "none" }
          : { stroke: "var(--border)" }
      }
      // The unit belongs to the figures, not to where a point stands along the x axis.
      formatter={(entry, _name, item) =>
        item.dataKey === "x" ? format.number(Number(entry)) : value(entry)
      }
      contentStyle={{
        background: "var(--popover)",
        border: "1px solid var(--border)",
        borderRadius: "var(--radius-container)",
        color: "var(--popover-foreground)"
      }}
      itemStyle={{ color: "var(--popover-foreground)" }}
    />
  );
  const legend =
    chart.series.length > 1 ? <Legend itemSorter={null} wrapperStyle={{ fontSize: 12 }} /> : null;
  const grid = <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" vertical={false} />;

  if (chart.type === "pie") {
    const slices = chart.labels.map((name, index) => ({
      name,
      value: chart.series[0]?.values[index] ?? 0,
      // A pie has up to twelve slices: past the colours, a repeat is lighter.
      fill: color(index),
      fillOpacity: index < COLORS.length ? 1 : 0.5
    }));
    return (
      <PieChart accessibilityLayer={false}>
        <Pie
          data={slices}
          dataKey="value"
          nameKey="name"
          stroke="var(--border)"
          isAnimationActive={false}
        />
        {tooltip}
        <Legend itemSorter={null} wrapperStyle={{ fontSize: 12 }} />
      </PieChart>
    );
  }
  if (chart.type === "scatter") {
    return (
      <ScatterChart accessibilityLayer={false} margin={MARGIN}>
        {grid}
        <XAxis
          type="number"
          dataKey="x"
          name={chart.xLabel ?? "x"}
          // Whole numbers, such as years or months, are not marked in between.
          allowDecimals={!chart.series.every((series) => series.x.every(Number.isInteger))}
          domain={["auto", "auto"]}
          tickFormatter={tick}
          {...AXIS}
        />
        <YAxis
          type="number"
          dataKey="y"
          name={chart.yLabel ?? "y"}
          width="auto"
          domain={["auto", "auto"]}
          tickFormatter={tick}
          {...AXIS}
        />
        {tooltip}
        {legend}
        {chart.series.map((series, at) => (
          <Scatter
            key={at}
            name={series.name}
            data={series.values.map((y, index) => ({ x: series.x[index], y }))}
            fill={color(at)}
            isAnimationActive={false}
          />
        ))}
      </ScatterChart>
    );
  }
  const rows = chart.labels.map((label, index) => ({
    label,
    ...Object.fromEntries(chart.series.map((series, at) => [`s${at}`, series.values[index]]))
  }));
  const axes = (
    <>
      {grid}
      <XAxis dataKey="label" minTickGap={8} {...AXIS} />
      {/* A bar is read from zero, a line by its shape: as the document's picture. */}
      <YAxis
        domain={chart.type === "line" ? ["auto", "auto"] : undefined}
        tickFormatter={tick}
        width="auto"
        {...AXIS}
      />
      {tooltip}
      {legend}
    </>
  );
  return chart.type === "line" ? (
    <LineChart accessibilityLayer={false} data={rows} margin={MARGIN}>
      {axes}
      {chart.series.map((series, at) => (
        <Line
          key={at}
          dataKey={`s${at}`}
          name={series.name}
          stroke={color(at)}
          strokeWidth={2}
          dot={{ r: 3, fill: color(at) }}
          isAnimationActive={false}
        />
      ))}
    </LineChart>
  ) : (
    <BarChart accessibilityLayer={false} data={rows} margin={MARGIN}>
      {axes}
      {chart.series.map((series, at) => (
        <Bar
          key={at}
          dataKey={`s${at}`}
          name={series.name}
          fill={color(at)}
          stackId={chart.stacked ? "values" : undefined}
          maxBarSize={72}
          isAnimationActive={false}
        />
      ))}
    </BarChart>
  );
}

/**
 * A chart of a step's text: drawn, with its figures in a table, as in the
 * document the step made. Where the document leaves the table out, it is a
 * click away, since the plot itself says nothing to a screen reader.
 */
export function RunChart({ chart }: { chart: RunChartSpec }) {
  const t = useTranslations();
  const titleId = useId();
  const [open, setOpen] = useState(false);
  const { columns, rows } = useFigures(chart);
  const table = (
    <Table<TableRow>
      aria-labelledby={titleId}
      data={rows}
      columns={columns}
      idKey="id"
      density="compact"
    />
  );
  return (
    <figure aria-labelledby={titleId} className="m-0 flex min-w-0 flex-col gap-2 pt-2 pb-4">
      <figcaption id={titleId}>
        <Text type="label" size="sm">
          {chart.title ?? t("flow_runs_chart_untitled")}
        </Text>
      </figcaption>
      <div aria-hidden="true" className="h-72 min-w-0">
        <ResponsiveContainer width="100%" height="100%">
          <Plot chart={chart} />
        </ResponsiveContainer>
      </div>
      {chart.table ? (
        table
      ) : (
        <LazyCollapsible
          isOpen={open}
          onOpenChange={setOpen}
          chevronPosition="start"
          trigger={
            <span className="block py-1.5 text-sm font-medium">{t("flow_runs_chart_figures")}</span>
          }
        >
          {table}
        </LazyCollapsible>
      )}
    </figure>
  );
}
