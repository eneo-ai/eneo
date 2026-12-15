import { describe, expect, it } from "vitest";
import { testTranslator } from "@/test/i18n";
import { diagramFits, flowDiagram } from "./flow-diagram";
import { diagramLayout, diagramTrace } from "./flow-diagram-layout";
import { phoneStepLayout } from "./flow-diagram-phone";
import { diagramNeighborhood, neighborhoodLine } from "./flow-diagram-scope";
import { makeStep } from "./flow-fixtures";

describe("diagramNeighborhood", () => {
  const steps = Array.from({ length: 30 }, (_, i) =>
    makeStep(i + 1, { input_source: "all_previous_steps" })
  );
  const prompts = new Map(steps.map((step) => [step.assistant_id, ""]));
  const diagram = flowDiagram(steps, prompts, testTranslator("sv"), 7)!;

  it("keeps the two nearest steps in each direction without links between them", () => {
    const original = structuredClone(diagram);
    const view = diagramNeighborhood(diagram, "s15");
    expect(diagramFits(diagram)).toBe(false);
    expect(diagramFits(view)).toBe(true);
    expect(neighborhoodLine(view, "s15")).toBe("13, 14 → 15 → 16, 17");
    expect(view.nodes.map((node) => node.id)).toEqual(["s13", "s14", "s15", "s16", "s17"]);
    expect(view.edges).toEqual([
      { source: "s13", target: "s15" },
      { source: "s14", target: "s15" },
      { source: "s15", target: "s16" },
      { source: "s15", target: "s17" }
    ]);
    expect(diagram).toEqual(original);
  });

  it("keeps the delivery alongside the nearest two of 29 inputs", () => {
    const view = diagramNeighborhood(diagram, "s30");
    expect(neighborhoodLine(view, "s30")).toBe("28, 29 → 30 → Leverans");
    expect(view.nodes.map((node) => node.id)).toEqual(["s28", "s29", "s30", "delivery"]);
    expect(view.edges).toEqual([
      { source: "s28", target: "s30" },
      { source: "s29", target: "s30" },
      { source: "s30", target: "delivery" }
    ]);
  });

  it("keeps a six-source fan readable on a short laptop screen", () => {
    const inputs = diagram.edges.filter(({ target }) => target === "s30");
    const view = diagramNeighborhood({ ...diagram, edges: inputs }, "s30", 6);
    const layout = diagramLayout(view, "LR", "step");
    const rows = layout.nodes.filter((node) => node.row);
    expect(rows).toHaveLength(6);
    expect(layout.height).toBeLessThanOrEqual(370);
    expect(layout.nodes.find(({ id }) => id === "s30")!.row).toBe(false);
  });

  it.each([true, false])(
    "keeps a simple phone excerpt aligned around the selected step (narrow %s)",
    (narrow) => {
      const view = diagramNeighborhood(diagram, "s30");
      const layout = phoneStepLayout(view, "s30", narrow, false);
      const rows = [...layout.nodes].sort((a, b) => a.y - b.y);
      expect(rows.map((node) => node.id)).toEqual(["s28", "s29", "s30", "delivery"]);
      for (const [index, node] of rows.entries()) {
        expect(node.row).toBe(true);
        expect(node.height).toBe(rows[0]!.height);
        expect(node.x + node.width / 2).toBe(layout.width / 2);
        const previous = rows[index - 1];
        if (previous) expect(node.y - (previous.y + previous.height)).toBeGreaterThanOrEqual(16);
      }
      const detail = phoneStepLayout(view, "s30", narrow, true);
      expect(detail.nodes.find((node) => node.id === "s30")!.row).toBe(false);
    }
  );

  it("plays parallel destinations together even when their phone rows differ", () => {
    const view = diagramNeighborhood(diagram, "s15", 6);
    const layout = phoneStepLayout(view, "s15", false, false);
    const { paths, duration } = diagramTrace(layout, "s15");
    expect(paths.filter(({ delay }) => delay === 0)).toHaveLength(3);
    expect(paths.filter(({ delay }) => delay === duration)).toHaveLength(3);
  });

  it("uses free rows on the other side and draws each dependency separately", () => {
    const view = diagramNeighborhood(diagram, "s30", 6);
    expect(neighborhoodLine(view, "s30")).toBe("25, 26, 27, 28, 29 → 30 → Leverans");
    const layout = phoneStepLayout(view, "s30", true, true);
    expect(layout.edges).toHaveLength(6);
    expect(layout.nodes).toHaveLength(7);
    const step = layout.nodes.find((node) => node.id === "s30")!;
    const inputs = layout.nodes.filter((node) => node.y < step.y);
    expect(inputs.map((node) => node.id)).toEqual(["s25", "s26", "s27", "s28", "s29"]);
    const destinations = layout.edges
      .filter((edge) => edge.target === "s30")
      .map((edge) =>
        edge.path
          .match(/[0-9.]+/g)!
          .slice(-2)
          .map(Number)
      );
    expect(new Set(destinations.map(([x, y]) => x + "," + y)).size).toBe(5);
    for (const [x, y] of destinations) {
      expect(x).toBe(step.x);
      expect(y).toBeGreaterThan(step.y);
      expect(y).toBeLessThan(step.y + step.height);
    }
  });

  it("identifies the final delivery without a dangling arrow", () => {
    const view = diagramNeighborhood(diagram, "delivery");
    expect(neighborhoodLine(view, "delivery")).toBe("30 → Leverans");
  });
});
