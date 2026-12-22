// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { testTranslator } from "@/test/i18n";
import { diagramFits, flowDiagram } from "./flow-diagram";
import { diagramJson, diagramPicture, withoutSketchNames } from "./flow-diagram-export";
import { diagramLayout, diagramSvg } from "./flow-diagram-layout";
import { makeStep } from "./flow-fixtures";
import { flowSketch, proposalDiagram } from "./flow-sketch";

const t = testTranslator("sv");

describe("diagramPicture", () => {
  it.each([
    ["json_template", "Text → JSON"],
    ["text_template", "Text → Text"],
    ["auto", "Text → Skicka via HTTP"],
    ["none", "Text → Skicka via HTTP"],
    [undefined, "Text → Skicka via HTTP"]
  ])("uses the HTTP body format for %s in the SVG and print image", (mode, line) => {
    const step = makeStep(1, {
      output_mode: "http_post",
      output_type: mode === "text_template" ? "json" : "text",
      output_config: {
        url: "https://private.example/",
        ...(mode && { body: { mode, template: '{"private":true}' } }),
        custom_headers: [{ name: "X-Private", secret: true, value: "private token" }]
      }
    });
    const diagram = flowDiagram([step], new Map([[step.assistant_id, "private"]]), t, 1)!;
    const picture = diagramPicture(diagram, "Kopplade resurser");
    const post = picture.nodes.find(({ id }) => id === "s1");
    expect(post?.lines).toEqual(["Steg 1", line, "HTTP POST"]);
    const svg = diagramSvg(picture, diagramLayout(picture));
    // A long label can wrap onto two lines in the image.
    const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
    const text = Array.from(doc.querySelectorAll("text"), (el) => el.textContent).join(" ");
    expect(text).toContain(line);
    expect(svg).not.toMatch(/private|https:/i);
  });
});

describe("diagramJson", () => {
  it("keeps a proposed review without exporting the model's text or inferred formats", () => {
    const diagram = proposalDiagram(
      [
        { name: "Privat", sources: [0], purpose: "Privat text", review: true },
        { name: "Privat fil", sources: [1], purpose: "Privat beskrivning" }
      ],
      t
    )!;
    const safe = withoutSketchNames(diagram);
    const review = t("flows_sketch_review");
    expect(safe.nodes[1]?.lines).toEqual(["Steg 1", review]);
    expect(safe.nodes[2]?.lines).toEqual(["Steg 2"]);
    for (const source of [diagram, safe]) {
      const json = diagramJson(source, "proposal");
      expect(json).not.toContain("Privat");
      expect(JSON.parse(json).nodes.slice(1)).toEqual([
        { ref: "step-1", kind: "step", order: 1, review },
        { ref: "step-2", kind: "step", order: 2 }
      ]);
    }
  });

  it("uses numbered steps and keeps free text outside every file", () => {
    const { diagram } = flowSketch(
      "```flow\n1. Ring Anna <- 0 | Kontrollera privat uppgift.\n```",
      t
    )!;
    const safe = withoutSketchNames(diagram);
    expect(JSON.stringify(safe)).not.toMatch(/Anna|privat/);
    expect(JSON.parse(diagramJson(safe, "proposal")).nodes[1]).toEqual({
      ref: "step-1",
      kind: "step",
      order: 1
    });
    expect(diagramJson(diagram, "proposal")).not.toContain("Ring Anna");
    expect(diagramJson(diagram, "proposal")).not.toContain("privat");
  });
  it("keeps all reads without proposal names, the answer or inferred formats", () => {
    const text = "Private answer\n\n```flow\n1. Läs ansökan <- 0\n2. Granska <- 0,1\n```";
    const { diagram } = flowSketch(text, t)!;
    expect(JSON.parse(diagramJson(diagram, "proposal"))).toEqual({
      schema_version: "eneo.flow.diagram.v1",
      kind: "proposal",
      title: diagram.title,
      description: diagram.description,
      nodes: [
        { ref: "source-1", kind: "source", label: "Det som skickas in" },
        { ref: "step-1", kind: "step", order: 1 },
        { ref: "step-2", kind: "step", order: 2 }
      ],
      edges: [
        { source: "source-1", target: "step-1" },
        { source: "source-1", target: "step-2" },
        { source: "step-1", target: "step-2" }
      ]
    });
  });

  it("distinguishes a delivery from HTTP header reads and exports only configured facts", () => {
    const steps = [
      makeStep(1, { user_description: "Private name", review_policy: { mode: "view" } }),
      makeStep(2, {
        output_mode: "template_fill",
        output_type: "docx",
        output_config: {
          template_asset_id: "private-template",
          bindings: { title: "{{step_1.output.text}}" }
        }
      }),
      makeStep(3, {
        output_mode: "http_post",
        output_config: {
          url: "https://private.example/",
          body: { mode: "run_result" },
          custom_headers: [{ name: "X-Private", value: "{{step_1.output.text}}" }]
        }
      })
    ];
    const prompts = new Map(steps.map((step) => [step.assistant_id, "Private instructions"]));
    const diagram = flowDiagram(steps, prompts, t, 7)!;
    const picture = diagramPicture(diagram, "Kopplade resurser");
    expect(picture.nodes.find((node) => node.id === "s3")?.lines).toEqual([
      "Steg 3",
      "Leverans → JSON",
      "HTTP POST"
    ]);
    expect(diagram.nodes.find((node) => node.id === "s3")?.lines).not.toContain("HTTP POST");
    const json = diagramJson(diagram, "configured");
    expect(json).not.toMatch(/private|https|step_1|assistant-|Steg nummer/i);
    expect(JSON.parse(json)).toEqual({
      schema_version: "eneo.flow.diagram.v1",
      kind: "configured",
      title: diagram.title,
      description: diagram.description,
      nodes: [
        {
          ref: "step-1",
          kind: "step",
          order: 1,
          input: "Text",
          operation: "Bearbeta med AI",
          output: "Text",
          review: "Pausar för godkännande"
        },
        { ref: "source-1", kind: "source", label: "Det som skickas in" },
        {
          ref: "step-2",
          kind: "step",
          order: 2,
          operation: "Fyll i Word-mall",
          output: "Word (.docx)"
        },
        {
          ref: "step-3",
          kind: "step",
          order: 3,
          input: "Leverans",
          operation: "Skickar leveransen via HTTP",
          external: "HTTP POST",
          output: "JSON"
        },
        { ref: "delivery", kind: "delivery", label: "Leverans", output: "Word (.docx)" }
      ],
      edges: [
        { source: "source-1", target: "step-1" },
        { source: "step-1", target: "step-2" },
        { source: "step-1", target: "step-3", label: "HTTP-huvud" },
        { source: "step-2", target: "delivery" },
        { source: "delivery", target: "step-3" }
      ]
    });
  });

  it("never serializes internal identifiers, extra display lines or future private fields", () => {
    const diagram = {
      title: "Diagram",
      description: "Description",
      settings: "private settings",
      nodes: [
        { id: "private-source", kind: "source" as const, lines: ["HTTP", "private URL"] },
        {
          id: "private-step",
          kind: "step" as const,
          order: 1,
          lines: ["Steg 1", "private step name"],
          prompt: "private prompt",
          details: { input: "Text", sample: "private content" }
        }
      ],
      edges: [{ source: "private-source", target: "private-step", value: "private header" }]
    };
    const json = diagramJson(diagram, "configured");
    expect(json).not.toContain("private");
    expect(JSON.parse(json)).toMatchObject({
      edges: [{ source: "source-1", target: "step-1" }]
    });
  });

  it("exports the complete graph even when only a neighbourhood fits on the canvas", () => {
    const steps = Array.from({ length: 30 }, (_, i) =>
      makeStep(i + 1, { input_source: "all_previous_steps" })
    );
    const prompts = new Map(steps.map((step) => [step.assistant_id, ""]));
    const diagram = flowDiagram(steps, prompts, t, 1)!;
    expect(diagramFits(diagram)).toBe(false);
    const graph = JSON.parse(diagramJson(diagram, "configured")) as {
      nodes: unknown[];
      edges: unknown[];
    };
    expect(graph.nodes).toHaveLength(32);
    expect(graph.edges).toHaveLength(437);
  });
});
