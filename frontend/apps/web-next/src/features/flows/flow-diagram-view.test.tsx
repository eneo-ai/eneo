// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { testTranslator } from "@/test/i18n";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import DiagramView from "./flow-diagram-view";
import { flowSketch } from "./flow-sketch";

// The canvas may not even contain the destination of a connection in a dense diagram.
const fitView = vi.hoisted(() => vi.fn());
vi.mock("./flow-diagram-canvas", async () => {
  const { useLayoutEffect } = await import("react");
  return {
    DiagramCanvas({ camera, start }: { camera: { current: unknown }; start?: string }) {
      useLayoutEffect(() => {
        camera.current = { fitView };
      }, [camera]);
      return <div data-testid="canvas" data-start={start} />;
    },
    useDiagramFit: () => ({})
  };
});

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

it("keeps a chosen step framed on a rotated phone and frames playback without a pan", () => {
  setViewport("phone");
  const t = testTranslator("sv");
  const { diagram } = flowSketch("```flow\n1. Läs <- 0\n2. Granska <- 1\n```", t)!;
  renderInApp(<DiagramView diagram={diagram} />);
  fireEvent.click(screen.getByRole("button", { name: "Steg 2 · Granska" }));
  expect(fitView).toHaveBeenLastCalledWith(expect.objectContaining({ duration: 240 }));
  act(() => setViewport("phone-landscape"));
  expect(screen.getByTestId("canvas").dataset.start).toBe("s2");
  fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_play") }));
  expect(fitView).toHaveBeenLastCalledWith(expect.objectContaining({ duration: 0 }));
});
