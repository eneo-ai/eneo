import { lazy, Suspense, useMemo } from "react";
import { MessageResponse } from "@/components/ai-elements/message";
import { textParts } from "./run-chart-spec";

// The chart library is loaded only for a text that holds a chart.
const RunChart = lazy(() => import("./run-chart").then((module) => ({ default: module.RunChart })));

/**
 * Text a step or the run produced, as Markdown through the chat's renderer
 * (GFM tables and lists, sanitizing, code and math). A line break inside a
 * paragraph stays a line break: step output (a transcript, a plain answer)
 * is often written line by line, and Markdown would join those lines. A chart
 * the text holds for the document it became (`textParts`) is drawn.
 */
export function RunText({ text }: { text: string }) {
  const parts = useMemo(() => textParts(text), [text]);
  return parts.map((part, index) =>
    part.kind === "chart" ? (
      <Suspense key={index} fallback={<div aria-busy="true" className="h-72" />}>
        <RunChart chart={part.chart} />
      </Suspense>
    ) : (
      <MessageResponse
        key={index}
        className="text-ax-text text-sm leading-relaxed [&_p]:whitespace-pre-line"
      >
        {part.text}
      </MessageResponse>
    )
  );
}
