// @vitest-environment jsdom
import { onlineManager } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as chunkRecovery from "@/lib/chunk-recovery";
import { testTranslator } from "@/test/i18n";
import { renderInApp } from "@/test/render";
import * as editorApi from "./editor/editor-api";
import { makeFlow } from "./flow-fixtures";
import type { FlowDiagram } from "./flow-diagram";
import { FlowDiagramButton, SketchOutline } from "./flow-diagram-dialog";
import { flowSketch, proposalDiagram } from "./flow-sketch";

// Exercise the real dialog and lazy boundary without measuring a canvas in jsdom.
const diagramView = () => ({
  default: ({
    diagram,
    names,
    refreshing
  }: {
    diagram: FlowDiagram;
    names?: Map<string, string>;
    refreshing?: boolean;
  }) => <button aria-disabled={refreshing}>{names?.get("s1") ?? diagram.description}</button>
});

beforeEach(() => {
  vi.doMock("./flow-diagram-view", diagramView);
});
afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.doUnmock("./flow-diagram-view");
});
const t = testTranslator("sv");
const sketch = flowSketch(
  "```flow\n1. Läs ansökan <- 0\n2. Kontrollera <- 1\n3. Skriv utkast <- 1,2\n```",
  t
)!.diagram;

describe("flow diagrams", () => {
  it("offers a manual reload on the first failure and keeps focus through retries", async () => {
    const reload = vi.fn();
    vi.stubGlobal("window", Object.create(window, { location: { value: { reload } } }));
    const claim = vi.spyOn(chunkRecovery, "handleChunkFailure");
    vi.doMock("./flow-diagram-view", () => {
      throw new Error("Module unavailable");
    });
    renderInApp(<FlowDiagramButton sketch={sketch} />);
    fireEvent.click(screen.getByRole("button", { name: t("flows_sketch_open") }));
    const dialog = within(await screen.findByRole("dialog"));
    const retry = await dialog.findByRole("button", { name: t("retry") });
    expect(dialog.getByText(t("flows_diagram_load_failed"))).toBeTruthy();
    expect(claim).toHaveBeenCalledOnce();
    const reloadButton = { name: t("session_reload") };
    expect(dialog.getByRole("button", reloadButton)).toBeTruthy();
    expect(reload).not.toHaveBeenCalled();
    retry.focus();
    fireEvent.click(retry);
    const reloadPage = await dialog.findByRole("button", reloadButton);
    expect(document.activeElement).toBe(dialog.getByRole("heading"));
    reloadPage.focus();
    act(() => onlineManager.setOnline(false));
    expect(await dialog.findByText(t("offline_banner_title"))).toBeTruthy();
    expect(reloadPage.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(reloadPage);
    fireEvent.click(reloadPage);
    expect(reload).not.toHaveBeenCalled();
    act(() => onlineManager.setOnline(true));
    expect(reloadPage.getAttribute("aria-disabled")).not.toBe("true");
    fireEvent.click(reloadPage);
    expect(reload).toHaveBeenCalledOnce();

    vi.doMock("./flow-diagram-view", diagramView);
    const tryAgain = dialog.getByRole("button", { name: t("retry") });
    tryAgain.focus();
    fireEvent.click(tryAgain);
    expect(await dialog.findByText(sketch.description)).toBeTruthy();
    expect(document.activeElement).toBe(dialog.getByRole("heading"));
    expect(dialog.queryByText(t("flows_diagram_load_failed"))).toBeNull();
  });

  it("explains a proposal and prepares a question about its own step, never a saved step link", async () => {
    const diagram = flowSketch(
      "```flow\n1. Läs ansökan <- 0\n2. Granska <- 1 | Hitta uppgifter som saknas.\n```",
      t
    )!.diagram;
    const ask = vi.fn();
    const { rerender } = renderInApp(<SketchOutline diagram={diagram} />);
    expect(screen.getByText("Hitta uppgifter som saknas.")).toBeTruthy();
    const name = t("flows_diagram_ask_step");
    expect(screen.queryByRole("button", { name })).toBeNull();
    rerender(<SketchOutline diagram={diagram} ask={ask} />);
    fireEvent.click(screen.getByRole("button", { name }));
    const item = await screen.findByRole("menuitem", { name: /Steg 2 · Granska/ });
    expect(ask).not.toHaveBeenCalled();
    fireEvent.click(item);
    expect(ask).toHaveBeenCalledWith(
      t("flows_diagram_ask_question", { order: 2, name: "Granska", sources: "Steg 1" })
    );
  });

  it("keeps the review with the output to check before creating a file", () => {
    const proposal = proposalDiagram(
      [
        { name: "Sammanfatta", sources: [0], purpose: "Skriv utkastet", review: true },
        { name: "Skapa PDF", sources: [1], purpose: "Använd den granskade texten" }
      ],
      t
    )!;
    renderInApp(<SketchOutline diagram={proposal} />);
    const [summary, pdf] = screen.getAllByRole("listitem");
    expect(within(summary!).getByText(t("flows_sketch_review"))).toBeTruthy();
    expect(within(pdf!).queryByText(t("flows_sketch_review"))).toBeNull();
  });

  it("numbers only the proposed steps and names their actual sources before opening the sketch", async () => {
    const { container } = renderInApp(<SketchOutline diagram={sketch} />);
    expect(document.querySelector("dialog")).toBeNull();
    expect(screen.getByText(t("flows_sketch_title"))).toBeTruthy();
    const list = screen.getByRole("list");
    expect(list.tagName).toBe("OL");
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    const expected = [
      ["Läs ansökan", "det du skickar in"],
      ["Kontrollera", "Steg 1"],
      ["Skriv utkast", "Steg 1, Steg 2"]
    ] as const;
    for (const [index, [name, sources]] of expected.entries()) {
      const row = within(rows[index]!);
      expect(row.getByText(name)).toBeTruthy();
      expect(row.getByText(t("flows_sketch_from", { sources }))).toBeTruthy();
    }
    fireEvent.click(screen.getByRole("button", { name: t("flows_sketch_open") }));
    const dialog = await screen.findByRole("dialog");
    expect(container.contains(dialog)).toBe(false);
    expect(await within(dialog).findByText(sketch.description)).toBeTruthy();
  });

  it("verifies a saved diagram on reconnect when prompts were ready offline", async () => {
    const flow = makeFlow();
    const check = Promise.withResolvers<typeof flow>();
    const getFlow = vi.spyOn(editorApi, "getFlow").mockReturnValue(check.promise);
    onlineManager.setOnline(false);
    renderInApp(
      <FlowDiagramButton
        read={() => sketch}
        names={() => new Map()}
        loading={false}
        verify={{ flowId: flow.id, revision: flow.draft_revision }}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_show") }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(await dialog.findByText(t("offline_banner_title"))).toBeTruthy();
    expect(dialog.queryByText(t("flows_diagram_loading"))).toBeNull();
    expect(dialog.queryByText(sketch.description)).toBeNull();
    expect(getFlow).not.toHaveBeenCalled();

    act(() => onlineManager.setOnline(true));
    expect(await dialog.findByText(t("flows_diagram_loading"))).toBeTruthy();
    expect(getFlow).toHaveBeenCalledOnce();
    expect(dialog.queryByText(sketch.description)).toBeNull();
    expect(dialog.queryByRole("heading", { name: sketch.title })).toBeNull();

    await act(async () => check.resolve(flow));
    expect(await dialog.findByText(sketch.description)).toBeTruthy();
    expect(dialog.getByRole("heading", { name: sketch.title })).toBeTruthy();
  });

  it("drops the previous diagram while the open dialog refreshes and shows the recovered revision", async () => {
    const read = vi.fn((): FlowDiagram | null => ({ ...sketch, title: "Revision 1" }));
    const props = {
      read,
      names: () => new Map([["s1", "Första namnet"]]),
      loading: false
    };
    const { rerender } = renderInApp(<FlowDiagramButton {...props} />);
    expect(read).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: t("flows_diagram_show") }));
    const dialog = within(await screen.findByRole("dialog"));
    const control = await dialog.findByText("Första namnet");
    control.focus();
    rerender(<FlowDiagramButton {...props} refreshing />);
    expect(dialog.getByText("Första namnet")).toBe(control);
    expect(document.activeElement).toBe(control);
    expect(control.getAttribute("aria-disabled")).toBe("true");
    rerender(<FlowDiagramButton {...props} />);
    expect(document.activeElement).toBe(control);
    expect(control.getAttribute("aria-disabled")).not.toBe("true");

    read.mockReturnValue({ ...sketch, title: "Ny revision", edges: sketch.edges.slice(0, 1) });
    rerender(<FlowDiagramButton {...props} />);
    const heading = dialog.getByRole("heading", { name: "Ny revision" });
    expect(document.activeElement).toBe(heading);
    const close = dialog.getByRole("button", { name: "Stäng" });
    close.focus();
    read.mockReturnValue({ ...sketch, title: "Revision 1" });
    rerender(<FlowDiagramButton {...props} />);
    expect(document.activeElement).toBe(close);
    dialog.getByText("Första namnet").focus();
    rerender(<FlowDiagramButton {...props} loading />);
    expect(document.activeElement).toBe(dialog.getByRole("heading"));
    expect(dialog.getByText(t("flows_diagram_loading"))).toBeTruthy();
    expect(dialog.queryByText("Första namnet")).toBeNull();
    expect(dialog.queryByText("Revision 1")).toBeNull();

    const failure = <p>{t("flow_step_editor_reload_failed")}</p>;
    rerender(<FlowDiagramButton {...props} failure={failure} />);
    expect(dialog.getByText(t("flow_step_editor_reload_failed"))).toBeTruthy();
    expect(dialog.queryByText("Första namnet")).toBeNull();

    read.mockReturnValue(null);
    rerender(<FlowDiagramButton {...props} />);
    expect(dialog.getByText(t("flows_diagram_unavailable"))).toBeTruthy();

    read.mockReturnValue({ ...sketch, title: "Revision 2" });
    rerender(<FlowDiagramButton {...props} names={() => new Map([["s1", "Andra namnet"]])} />);
    expect(await dialog.findByText("Andra namnet")).toBeTruthy();
    expect(dialog.getByText("Revision 2")).toBeTruthy();
    expect(dialog.queryByText("Första namnet")).toBeNull();
    expect(dialog.queryByText(t("flows_diagram_unavailable"))).toBeNull();
  });
});
