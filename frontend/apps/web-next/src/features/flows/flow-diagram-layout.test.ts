// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import type { FlowDiagram } from "./flow-diagram";
import {
  diagramBounds,
  diagramFocus,
  diagramLayout,
  diagramSvg,
  diagramTrace
} from "./flow-diagram-layout";

const diagram: FlowDiagram = {
  title: "Konfigurerat flöde · revision 12",
  description:
    "Numren visar körordningen. Pilarna visar vilka källor stegen läser och vad som ingår i leveransen.",
  nodes: [
    { id: "material", kind: "source", lines: ["Det som skickas in"] },
    { id: "s1", kind: "step", order: 1, lines: ["Steg 1", "Text → Text, bearbetas med AI"] },
    {
      id: "s2",
      kind: "step",
      order: 2,
      lines: ["Steg 2", "Text → Word-dokument, ifylld Word-mall"]
    },
    { id: "delivery", kind: "delivery", lines: ["Leverans"] },
    { id: "s3", kind: "step", order: 3, lines: ["Steg 3", "Skickar leveransen via HTTP"] }
  ],
  edges: [
    { source: "material", target: "s1" },
    { source: "material", target: "s2" },
    { source: "s2", target: "delivery" },
    { source: "delivery", target: "s3" },
    { source: "s1", target: "s3", label: "HTTP-huvud" }
  ]
};

function coordinates(path: string) {
  return path.match(/-?\d+(?:\.\d+)?/g)!.map(Number);
}

it("keeps a selected step legible as the viewport narrows or the inspector grows", () => {
  const step = [{ id: "s2" }];
  const playback = [{ id: "s1" }, ...step];
  const geometry = { width: 1200, height: 320 };
  expect(diagramFocus(step, geometry, 1440, 400)).toBeUndefined();
  expect(diagramFocus(step, geometry, 780, 400)).toEqual(step);
  expect(diagramFocus(step, geometry, 1440, 280)).toEqual(step);
  expect(diagramFocus(undefined, geometry, 780, 400)).toBeUndefined();
  expect(diagramFocus(playback, geometry, 1440, 400)).toEqual(playback);
});

describe("diagramLayout", () => {
  it("keeps labeled connections on their node faces and inside the diagram", () => {
    const original = structuredClone(diagram);
    const layout = diagramLayout(diagram);
    expect(diagram).toEqual(original);
    expect(diagramLayout(diagram)).toEqual(layout);
    expect(layout.nodes).toHaveLength(diagram.nodes.length);
    expect(layout.edges).toHaveLength(diagram.edges.length);
    for (const node of layout.nodes) {
      expect(node.x).toBeGreaterThanOrEqual(0);
      expect(node.y).toBeGreaterThanOrEqual(0);
      expect(node.x + node.width).toBeLessThanOrEqual(layout.width);
      expect(node.y + node.height).toBeLessThanOrEqual(layout.height);
    }
    const nodes = new Map(layout.nodes.map((n) => [n.id, n]));
    for (const edge of layout.edges) {
      const from = nodes.get(edge.source)!;
      const to = nodes.get(edge.target)!;
      expect(from.y + from.height).toBeLessThan(to.y);
      const points = coordinates(edge.path);
      expect(points[1]).toBe(from.y + from.height);
      expect(points.at(-1)).toBe(to.y);
      expect(Math.abs(points[0]! - from.x - from.width / 2)).toBeLessThan(from.width / 2);
      expect(Math.abs(points.at(-2)! - to.x - to.width / 2)).toBeLessThan(to.width / 2);
      expect(edge.path).not.toMatch(/undefined|NaN|Infinity/);
    }
    const header = layout.edges.find((e) => e.label)!;
    const inputs = layout.edges.filter((edge) => edge.target === header.target);
    expect(new Set(inputs.map((edge) => coordinates(edge.path).at(-2))).size).toBe(inputs.length);
    expect(header.labelX).toBeGreaterThan(0);
    expect(header.labelX).toBeLessThan(layout.width);
    expect(header.labelY).toBeGreaterThan(nodes.get(header.source)!.y);
    expect(header.labelY).toBeLessThan(nodes.get(header.target)!.y);
  });

  it.each(["TB", "LR"] as const)(
    "centers parallel siblings and routes a direct dependency between them in %s",
    (direction) => {
      const branch: FlowDiagram = {
        ...diagram,
        nodes: [
          diagram.nodes[0]!,
          { id: "s1", kind: "step", lines: ["Steg 1"] },
          diagram.nodes[2]!,
          diagram.nodes[3]!
        ],
        edges: [
          ...diagram.edges.slice(0, 2),
          { source: "s1", target: "delivery" },
          { source: "s2", target: "delivery" },
          { source: "material", target: "delivery" }
        ]
      };
      const layout = diagramLayout(branch, direction);
      expect(layout.direction).toBe(direction);
      const vertical = direction === "TB";
      const axis = vertical ? "y" : "x";
      const cross = vertical ? "x" : "y";
      const size = vertical ? "width" : "height";
      const center = (node: (typeof layout.nodes)[number]) => node[cross] + node[size] / 2;
      const source = layout.nodes[0]!;
      const first = layout.nodes[1]!;
      const second = layout.nodes[2]!;
      const end = layout.nodes[3]!;
      expect(first.height).toBe(second.height);
      expect(first.height).toBeGreaterThanOrEqual(88);
      expect(source.height).toBeGreaterThanOrEqual(54);
      expect(first[axis]).toBe(second[axis]);
      expect(first[cross] + first[size]).toBeLessThan(second[cross]);
      expect(center(source)).toBe(center(end));
      expect((center(first) + center(second)) / 2).toBe(center(source));
      const paths = layout.edges.map((edge) => coordinates(edge.path));
      const direct = paths.at(-1)!;
      expect(direct.slice(0, 2)).toEqual(
        vertical
          ? [center(source), source.y + source.height]
          : [source.x + source.width, center(source)]
      );
      expect(direct.slice(-2)).toEqual(vertical ? [center(end), end.y] : [end.x, center(end)]);
      expect(new Set(paths.slice(2).map((path) => path.slice(-2).join(","))).size).toBe(3);
      expect(
        direct.filter((_, i) => i % 2 === (vertical ? 0 : 1)).every((x) => x === center(source))
      ).toBe(true);
      expect(diagramSvg(branch, layout)).toContain(layout.edges.at(-1)!.path);
    }
  );

  it.each(["TB", "LR"] as const)(
    "aligns sequential steps and separates bypass arrows in %s",
    (direction) => {
      const nodes = Array.from({ length: 6 }, (_, i) => ({
        id: String(i),
        kind: "step" as const,
        lines: ["Steg " + i]
      }));
      const edges = nodes
        .slice(1)
        .flatMap(({ id }, i) => [
          { source: String(i), target: id },
          ...(i > 0 ? [{ source: String(i - 1), target: id }] : [])
        ]);
      const view = diagramLayout({ ...diagram, nodes, edges }, direction);
      const vertical = direction === "TB";
      const centers = view.nodes.map((n) => (vertical ? n.x + n.width / 2 : n.y + n.height / 2));
      expect(new Set(centers).size).toBe(1);
      const center = centers[0]!;
      const cross = (path: string) =>
        coordinates(path).filter((_, i) => i % 2 === (vertical ? 0 : 1));
      for (const node of nodes.slice(2)) {
        const [direct, bypass] = view.edges
          .filter((e) => e.target === node.id)
          .map((e) => cross(e.path));
        expect(direct!.every((x) => x === center)).toBe(true);
        expect(Math.abs(bypass!.at(-1)! - center)).toBeGreaterThanOrEqual(16);
        const box = view.nodes[Number(node.id) - 1]!;
        const half = (vertical ? box.width : box.height) / 2;
        expect(bypass!.some((x) => Math.abs(x - center) > half)).toBe(true);
      }
    }
  );

  it.each(["TB", "LR"] as const)(
    "keeps header labels inside the full diagram and the selected path in %s",
    (direction) => {
      const chain = Array.from({ length: 9 }, (_, i) => ({
        id: String(i),
        kind: "step" as const,
        lines: ["Step " + i]
      }));
      const edges = [
        ...chain.slice(1).map(({ id }, i) => ({ source: String(i), target: id })),
        ...["0", "1", "3", "5"].map((source) => ({ source, target: "8", label: "HTTP-huvud" }))
      ];
      const layout = diagramLayout({ ...diagram, nodes: chain, edges }, direction);
      const headers = layout.edges.filter((edge) => edge.label);
      const trace = diagramTrace(layout, "8");
      for (const header of headers) {
        for (const frame of [diagramBounds(layout), diagramBounds(layout, trace.nodes)]) {
          expect(header.labelX - 56).toBeGreaterThanOrEqual(frame.x);
          expect(header.labelX + 56).toBeLessThanOrEqual(frame.x + frame.width);
          expect(header.labelY - 12).toBeGreaterThanOrEqual(frame.y);
          expect(header.labelY + 12).toBeLessThanOrEqual(frame.y + frame.height);
        }
      }
      const before = layout.nodes[7]!;
      const distances = headers.map(({ labelX, labelY }) => {
        if (direction === "TB") {
          expect(labelY - 12).toBeGreaterThan(before.y + before.height);
          return Math.abs(labelX - layout.width / 2);
        }
        expect(labelX - 56).toBeGreaterThan(before.x + before.width);
        return Math.abs(labelY - layout.height / 2);
      });
      expect(distances).toEqual([...distances].sort((a, b) => b - a));
    }
  );

  it("breaks wide characters before they can overflow the image or the map", () => {
    const word = "W".repeat(24);
    const layout = diagramLayout({
      ...diagram,
      nodes: [{ id: "s1", kind: "step", lines: [word] }],
      edges: []
    });
    expect(layout.nodes[0]!.lines).toEqual(["W".repeat(12), "W".repeat(12)]);
  });

  it("keeps all letters in long Swedish words and allows enough room for every line", () => {
    const word = "Samhällsbyggnadsförvaltningens handläggningsförfaranden";
    const layout = diagramLayout({
      ...diagram,
      nodes: [{ id: "s1", kind: "step", lines: [word] }],
      edges: []
    });
    const node = layout.nodes[0]!;
    expect(node.lines.every((line) => line.length <= 24)).toBe(true);
    expect(node.lines.join("").replaceAll(" ", "")).toBe(word.replaceAll(" ", ""));
    expect(node.height).toBeGreaterThanOrEqual(node.lines.length * 20 + 52);
  });
});

describe("diagramTrace", () => {
  it.each(["LR", "TB"] as const)("follows the delivery before the sender in %s", (direction) => {
    const view = diagramLayout(diagram, direction);
    const { paths, end } = diagramTrace(view, null);
    const delays = new Map(paths.map(({ id, delay }) => [id, delay]));
    expect(delays.get("material-s2")).toBe(0);
    expect(delays.get("s2-delivery")).toBeLessThan(delays.get("delivery-s3")!);
    expect(delays.get("s1-s3")).toBe(delays.get("delivery-s3"));
    expect(end).toBeLessThan(2500);
  });

  it("plays just the highlighted links, starting immediately even at a source", () => {
    const view = diagramLayout(diagram);
    const { paths, nodes, duration, end } = diagramTrace(view, "delivery");
    expect(nodes).toEqual([{ id: "s2" }, { id: "delivery" }, { id: "s3" }]);
    expect(diagramTrace(view, null).nodes).toBeUndefined();
    expect(paths.map(({ id, delay }) => [id, delay])).toEqual([
      ["s2-delivery", 0],
      ["delivery-s3", duration]
    ]);
    expect(end).toBe(2 * duration);
    expect(diagramTrace(view, "material").paths.map(({ delay }) => delay)).toEqual([0, 0]);
  });
});

describe("diagramSvg", () => {
  it("exports a standalone, labelled image with the same paths and visible wrapped explanation", () => {
    const layout = diagramLayout(diagram);
    const svg = diagramSvg(diagram, layout);
    expect(svg).toBe(diagramSvg(diagram, layout));
    expect(svg).not.toMatch(/foreignObject|href=|light-dark|var\(|NaN|undefined/);
    const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
    expect(doc.querySelector("parsererror")).toBeNull();
    expect(doc.querySelector("title")?.textContent).toBe(diagram.title);
    expect(doc.querySelector("desc")?.textContent).toBe(diagram.description);
    const text = Array.from(doc.querySelectorAll("text"), (el) => el.textContent).join(" ");
    expect(text).toContain(diagram.title);
    expect(text).toContain(diagram.description);
    expect(text).toContain("HTTP-huvud");
    const paths = Array.from(doc.querySelectorAll('path[marker-end="url(#arrow)"]'), (p) =>
      p.getAttribute("d")
    );
    expect(paths).toEqual(layout.edges.map((e) => e.path));
    const fills = Array.from(doc.querySelectorAll("rect[stroke]"), (el) => el.getAttribute("fill"));
    expect(new Set(fills).size).toBe(3);
  });

  it("escapes all text, including the edge label, as XML", () => {
    const text = '<script>&"Å"</script>';
    const hostile: FlowDiagram = {
      title: text,
      description: text,
      nodes: [
        { id: "a", kind: "step", lines: [text] },
        { id: "b", kind: "step", lines: ["B"] }
      ],
      edges: [{ source: "a", target: "b", label: text }]
    };
    const svg = diagramSvg(hostile, diagramLayout(hostile));
    const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
    expect(doc.querySelector("parsererror,script")).toBeNull();
    expect(
      Array.from(doc.querySelectorAll("text")).filter((el) => el.textContent === text)
    ).toHaveLength(4);
  });
});
