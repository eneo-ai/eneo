// @vitest-environment jsdom
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { testTranslator } from "@/test/i18n";
import { renderInApp } from "@/test/render";
import { DiagramDownload } from "./flow-diagram-download";
import { diagramLayout } from "./flow-diagram-layout";
import { flowSketch } from "./flow-sketch";

const t = testTranslator("sv");

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("prints the whole list with an excerpt and includes proposal names only for the chosen file", async () => {
  const { diagram } = flowSketch(
    "```flow\n1. Ring Anna <- 0 | Kontrollera privat uppgift.\n2. Granska <- 1\n3. Svara <- 1,2\n```",
    t
  )!;
  const image = {
    ...diagram,
    title: "Utsnitt",
    description: "Steg 1 · 1 av 3 kopplingar.",
    nodes: diagram.nodes.slice(0, 2),
    edges: diagram.edges.slice(0, 1)
  };
  renderInApp(
    <DiagramDownload diagram={diagram} image={image} geometry={diagramLayout(image)} proposal />
  );
  const open = vi.spyOn(window, "open");
  const print = async () => {
    const doc = document.implementation.createHTMLDocument();
    const tab = { document: doc, opener: window, print: vi.fn() };
    open.mockReturnValueOnce(tab as unknown as Window);
    fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_export") }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Skriv ut/ }));
    expect(open).toHaveBeenLastCalledWith("", "_blank");
    expect(tab.opener).toBeNull();
    expect(doc.querySelectorAll("li")).toHaveLength(3);
    expect(doc.querySelector("li:last-child dd")?.textContent).toBe("Steg 1, Steg 2");
    expect(doc.querySelector("figcaption")?.textContent).toContain(image.description);
    const picture = doc.images[0]!;
    expect(picture.alt).toBe(image.title);
    const svg = decodeURIComponent(picture.src);
    expect(svg).not.toContain("Steg 3");
    expect(tab.print).not.toHaveBeenCalled();
    picture.dispatchEvent(new Event("load"));
    expect(tab.print).toHaveBeenCalledOnce();
    expect(doc.body.textContent + svg).not.toContain("privat");
    return { text: doc.body.textContent, svg };
  };
  const anonymous = await print();
  expect(anonymous.text).not.toContain("Anna");
  expect(anonymous.svg).not.toContain("Anna");
  fireEvent.click(screen.getByRole("checkbox", { name: t("flows_diagram_names") }));
  const named = await print();
  expect(named.text).toContain("Ring Anna");
  expect(named.svg).toContain("Ring Anna");
  expect(await print()).toEqual(anonymous);
});
