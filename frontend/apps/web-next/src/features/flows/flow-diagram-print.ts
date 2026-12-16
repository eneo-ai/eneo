import type { FlowDiagram } from "./flow-diagram";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** The picture may show an excerpt. Always describe the complete, export-safe model. */
export function printDiagram(
  diagram: FlowDiagram,
  image: string,
  t: Translate,
  excerpt?: string
): boolean {
  // Open synchronously from the button. Even browser-generated headers should
  // only see about:blank and the public diagram title, never the workspace URL.
  const tab = window.open("", "_blank");
  if (!tab) return false;
  tab.opener = null;
  const doc = tab.document;
  doc.documentElement.lang = document.documentElement.lang;
  doc.title = diagram.title;
  const viewport = doc.createElement("meta");
  viewport.name = "viewport";
  viewport.content = "width=device-width, initial-scale=1";
  doc.head.append(viewport);

  function add<K extends keyof HTMLElementTagNameMap>(
    parent: HTMLElement,
    tag: K,
    text = "",
    style = ""
  ) {
    const child = doc.createElement(tag);
    child.textContent = text;
    child.style.cssText = style;
    parent.append(child);
    return child;
  }

  doc.body.style.cssText =
    "margin:0 auto;max-width:180mm;padding:4mm;font:11pt/1.4 system-ui,sans-serif;overflow-wrap:anywhere";
  const main = add(doc.body, "main");
  const heading = add(main, "header", "", "break-inside:avoid;break-after:avoid");
  add(heading, "h1", diagram.title, "font-size:17pt;line-height:1.2;margin:0 0 2mm");
  add(heading, "p", diagram.description, "margin:0 0 3mm");
  if (diagram.nodes.some((node) => node.details?.resources?.length)) {
    add(heading, "p", t("flows_diagram_resources_hint"), "margin:0 0 3mm");
  }
  const figure = add(main, "figure", "", "margin:0;break-inside:avoid");
  const picture = add(
    figure,
    "img",
    "",
    "display:block;margin:0 auto;max-width:100%;max-height:135mm"
  );
  const svg = new DOMParser().parseFromString(image, "image/svg+xml");
  picture.alt = svg.querySelector("title")?.textContent || diagram.title;
  if (excerpt) {
    add(figure, "figcaption", excerpt + " " + t("flows_diagram_print_scope"), "margin:2mm 0 0");
  }
  const count = t("flows_diagram_print_count", {
    steps: diagram.nodes.filter((node) => node.kind === "step").length,
    edges: diagram.edges.length
  });
  add(main, "h2", count, "font-size:14pt;margin:5mm 0 2mm;break-after:avoid");
  const steps = add(main, "ol", "", "list-style:none;padding:0;margin:0");
  steps.setAttribute("role", "list");
  const labels = new Map(diagram.nodes.map((node) => [node.id, node.lines[0]]));
  const sources = new Map<string, string[]>();
  for (const { source, target, label } of diagram.edges) {
    const list = sources.get(target) ?? [];
    const name = labels.get(source)!;
    list.push(label ? name + " (" + label + ")" : name);
    sources.set(target, list);
  }
  for (const node of diagram.nodes) {
    if (node.kind === "source") continue;
    const delivery = node.kind === "delivery";
    const item = add(
      delivery ? main : steps,
      delivery ? "section" : "li",
      "",
      "break-inside:avoid;border-top:1px solid;padding:3mm 0"
    );
    const { details, lines } = node;
    const title = details ? lines[0] : lines.join(" · ");
    add(item, delivery ? "h2" : "h3", title, "font-size:12pt;margin:0 0 1mm");
    const fields = add(
      item,
      "dl",
      "",
      "margin:0;display:grid;grid-template-columns:30% 1fr;gap:0.5mm 3mm"
    );
    const field = (key: string, value?: string) => {
      if (!value) return;
      add(fields, "dt", t(key), "font-weight:600");
      add(fields, "dd", value, "margin:0");
    };
    // Each dependency appears once, at its destination, including header reads.
    field("flows_diagram_sources", sources.get(node.id)?.join(", "));
    field("flows_diagram_in", details?.input);
    field("flows_diagram_does", details?.operation);
    field("flows_diagram_resources", details?.resources?.join(", "));
    field("flows_diagram_review", details?.review);
    field("flows_diagram_out", details?.output);
    field("mcp_section_connection", details?.external);
  }

  // SVG image mode isolates its markup and local fragment references. Wait for
  // the image before printing. The text is still complete if rendering fails.
  picture.onload = picture.onerror = () => {
    if (!tab.closed) tab.print();
  };
  picture.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(image);
  return true;
}
