// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { testTranslator } from "@/test/i18n";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { flowDiagram } from "./flow-diagram";
import DiagramView from "./flow-diagram-view";
import { makeStep } from "./flow-fixtures";
import { flowSketch } from "./flow-sketch";

// The canvas may not even contain the destination of a connection in a dense diagram.
const { fitView, zoomIn, zoomOut } = vi.hoisted(() => ({
  fitView: vi.fn(),
  zoomIn: vi.fn(),
  zoomOut: vi.fn()
}));
vi.mock("./flow-diagram-canvas", async (importOriginal) => {
  const { useLayoutEffect } = await import("react");
  return {
    DiagramCanvas({ camera, start }: { camera: { current: unknown }; start?: string }) {
      useLayoutEffect(() => {
        camera.current = { fitView, zoomIn, zoomOut };
      }, [camera]);
      return <div data-testid="canvas" data-start={start} />;
    },
    frameDiagram: (await importOriginal<typeof import("./flow-diagram-canvas")>()).frameDiagram,
    useDiagramFit: () => ({})
  };
});

afterEach(cleanup);

it("shows both sources when a saved step combines the previous result with an upload", () => {
  setViewport("phone");
  const t = testTranslator("sv");
  const steps = [
    makeStep(1),
    makeStep(2, {
      input_config: { runtime_input: { enabled: true, input_format: "document" } }
    })
  ];
  const prompts = new Map(steps.map((step) => [step.assistant_id, ""]));
  const diagram = flowDiagram(steps, prompts, t, 1)!;
  renderInApp(<DiagramView diagram={diagram} names={new Map()} />);
  const details = () => within(screen.getByRole("region", { name: t("flows_diagram_selected") }));
  fireEvent.click(details().getByRole("button", { name: "Steg 2" }));
  expect(details().getByText("Text och dokument (valfri uppladdning)")).toBeTruthy();
  expect(details().getByRole("button", { name: "Steg 1" })).toBeTruthy();
  expect(details().getByRole("button", { name: "Det som skickas in" })).toBeTruthy();
});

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

it("returns from the overview to the same step without changing the export scope", async () => {
  setViewport("phone");
  const t = testTranslator("sv");
  const { diagram } = flowSketch(
    "```flow\n1. Läs <- 0\n2. Kontrollera <- 1\n3. Slå upp <- 1\n4. Bearbeta <- 1,2\n5. Bedöm <- 1,2,3,4\n6. Beräkna <- 3\n7. Skriv svar <- 5,6\n8. Avsluta <- 5,7\n```",
    t
  )!;
  renderInApp(<DiagramView diagram={diagram} />);
  const step = "Steg 5 · Bedöm";
  const details = () => within(screen.getByRole("region", { name: t("flows_diagram_selected") }));
  fireEvent.click(details().getByRole("button", { name: step }));
  expect(details().getAllByRole("button")).toHaveLength(6);
  fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_all_steps") }));
  expect(await screen.findByText("Bedöm")).toBeTruthy();
  fireEvent.click(await screen.findByText(t("flows_diagram_show_all")));
  expect(screen.getByTestId("canvas").dataset.start).toBeUndefined();
  const back = screen.getByRole("button", { name: t("flows_diagram_connections") });
  back.focus();
  fireEvent.click(back);
  expect(document.activeElement).toBe(
    screen.getByRole("button", { name: t("flows_diagram_all_steps") })
  );
  expect(details().getByText(step)).toBeTruthy();
  expect(details().getAllByRole("button")).toHaveLength(6);
  fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_export") }));
  expect(await screen.findByText(t("flows_diagram_download"))).toBeTruthy();
});

it("distinguishes steps with the same name and input in the step list", async () => {
  setViewport("phone");
  const t = testTranslator("sv");
  const steps = Array.from({ length: 8 }, (_, i) =>
    makeStep(i + 1, { input_source: "flow_input" })
  );
  const prompts = new Map(steps.map((step) => [step.assistant_id, ""]));
  const names = new Map([
    ["s1", "Kontrollera"],
    ["s2", "Kontrollera"]
  ]);
  renderInApp(<DiagramView diagram={flowDiagram(steps, prompts, t, 1)!} names={names} />);
  fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_all_steps") }));
  const menu = within(await screen.findByRole("dialog"));
  expect(menu.getByText("Steg 1 · Kontrollera")).toBeTruthy();
  fireEvent.click(menu.getByText("Steg 2 · Kontrollera"));
  const details = within(screen.getByRole("region", { name: t("flows_diagram_selected") }));
  expect(details.getByText("Steg 2 · Kontrollera")).toBeTruthy();
});

it("follows the overview action into All steps when the toolbar narrows", async () => {
  setViewport("desktop");
  const t = testTranslator("sv");
  const steps = Array.from({ length: 8 }, (_, i) => makeStep(i + 1));
  const prompts = new Map(steps.map((step) => [step.assistant_id, ""]));
  renderInApp(<DiagramView diagram={flowDiagram(steps, prompts, t, 1)!} />);
  screen.getByRole("button", { name: t("flows_diagram_show_all") }).focus();
  act(() => setViewport("phone"));
  const menu = screen.getByRole("button", { name: t("flows_diagram_all_steps") });
  await waitFor(() => expect(document.activeElement).toBe(menu));
  fireEvent.click(menu);
  fireEvent.click(await screen.findByText(t("flows_diagram_show_all")));
  expect(screen.getByRole("button", { name: t("flows_diagram_connections") })).toBeTruthy();
});

it("keeps focus on play and stop across the phone breakpoint", () => {
  setViewport("desktop");
  const t = testTranslator("sv");
  const { diagram } = flowSketch("```flow\n1. Läs <- 0\n2. Granska <- 1\n```", t)!;
  renderInApp(<DiagramView diagram={diagram} />);
  const button = screen.getByRole("button", { name: t("flows_diagram_play") });
  button.focus();
  act(() => setViewport("phone"));
  expect(document.activeElement).toBe(button);
  fireEvent.click(button);
  act(() => setViewport("desktop"));
  expect(screen.getByRole("button", { name: t("flows_diagram_stop") })).toBe(button);
  expect(document.activeElement).toBe(button);
});

it("zooms in and out without animation", () => {
  setViewport("desktop");
  const t = testTranslator("sv");
  const { diagram } = flowSketch("```flow\n1. Läs <- 0\n2. Granska <- 1\n```", t)!;
  renderInApp(<DiagramView diagram={diagram} />);
  fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_zoom_in") }));
  expect(zoomIn).toHaveBeenCalledExactlyOnceWith({ duration: 0 });
  fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_zoom_out") }));
  expect(zoomOut).toHaveBeenCalledExactlyOnceWith({ duration: 0 });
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
