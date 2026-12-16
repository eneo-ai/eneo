import { describe, expect, it } from "vitest";
import { testTranslator } from "@/test/i18n";
import { diagramFits, flowDiagram } from "./flow-diagram";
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

  it("identifies the final delivery without a dangling arrow", () => {
    const view = diagramNeighborhood(diagram, "delivery");
    expect(neighborhoodLine(view, "delivery")).toBe("30 → Leverans");
  });
});
