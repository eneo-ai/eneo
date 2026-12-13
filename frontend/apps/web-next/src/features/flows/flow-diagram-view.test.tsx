// @vitest-environment jsdom
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { testTranslator } from "@/test/i18n";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import DiagramView from "./flow-diagram-view";
import { flowSketch } from "./flow-sketch";

// The canvas may not even contain the destination of a connection in a dense diagram.
vi.mock("./flow-diagram-canvas", () => ({
  DiagramCanvas: () => null,
  useDiagramFit: () => ({})
}));

afterEach(cleanup);

it("follows a direct dependency in either direction and keeps focus in the new details", () => {
  setViewport("phone");
  const t = testTranslator("sv");
  const { diagram } = flowSketch(
    "```flow\n1. Läs ansökan <- 0\n2. Granska <- 1\n3. Skriv utkast <- 1,2\n```",
    t
  )!;
  renderInApp(<DiagramView diagram={diagram} />);
  const details = () => screen.getByRole("region", { name: t("flows_diagram_selected") });
  const follow = (name: string) => {
    const button = within(details()).getByRole("button", { name });
    button.focus();
    fireEvent.click(button);
    expect(document.activeElement).toBe(details());
    expect(within(details()).getByText(name)).toBeTruthy();
  };
  follow("Steg 3 · Skriv utkast");
  follow("Steg 2 · Granska");
  follow("Steg 1 · Läs ansökan");
  follow("Det som skickas in");
});
