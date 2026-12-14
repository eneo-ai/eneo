// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNameToHoldVisibleText, expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { ComposerAttachments } from "./attachments";
import type { Capability } from "@/features/capabilities/capabilities";
import type { ChatCapability } from "./chat-capabilities";
import { ChatTools, type McpServerSummary } from "./mcp-controls";
import { McpSnippetButton } from "./message-parts";

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

function renderInChat(ui: React.ReactNode) {
  return renderInApp(ui);
}

const servers: McpServerSummary[] = [
  { id: "lou", name: "LOU-register", description: "Tröskelvärden och praxis", icon_url: null },
  { id: "diarium", name: "Diarium", description: null, icon_url: null }
];

const capabilities: ChatCapability[] = [
  { purpose: "web_search", available: true, reason: null },
  { purpose: "image_generation", available: false, reason: "no_active_provider" }
];

function McpHarness({
  onDisabled = vi.fn(),
  onDisabledCapabilities = vi.fn(),
  withCapabilities = false,
  modelSupportsTools
}: {
  onDisabled?: (ids: Set<string>) => void;
  onDisabledCapabilities?: (purposes: Set<Capability>) => void;
  withCapabilities?: boolean;
  modelSupportsTools?: boolean;
}) {
  const [disabled, setDisabled] = useState<Set<string>>(new Set(["diarium"]));
  const [disabledCapabilities, setDisabledCapabilities] = useState<Set<Capability>>(new Set());
  const [autoAccept, setAutoAccept] = useState(false);
  return (
    <ChatTools
      capabilities={withCapabilities ? capabilities : []}
      disabledCapabilities={disabledCapabilities}
      servers={servers}
      disabledServerIds={disabled}
      autoAcceptTools={autoAccept}
      modelSupportsTools={modelSupportsTools}
      onDisabledToolsChange={({ capabilities, serverIds }) => {
        onDisabledCapabilities(capabilities);
        setDisabledCapabilities(capabilities);
        onDisabled(serverIds);
        setDisabled(serverIds);
      }}
      onAutoAcceptToolsChange={setAutoAccept}
    />
  );
}

describe("ChatTools", () => {
  it("offers a read-only sketch without an unrelated approval switch", async () => {
    renderInChat(
      <ChatTools
        flowSketch={{ enabled: true, onChange: vi.fn() }}
        autoAcceptTools
        onAutoAcceptToolsChange={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 1 av 1 aktiv" }));
    const panel = await screen.findByRole("dialog", { name: "Verktyg" });
    expect(within(panel).getAllByRole("switch")).toHaveLength(1);
    expect(
      within(panel).getByRole("switch", { name: "Flödesskisser", checked: true })
    ).toBeTruthy();
  });

  it("counts sketching with the functions and includes it in both bulk actions", async () => {
    const setSketch = vi.fn();
    const setCapabilities = vi.fn();
    renderInChat(
      <ChatTools
        flowSketch={{ enabled: false, onChange: setSketch }}
        capabilities={[{ purpose: "charts", available: true, reason: null }]}
        autoAcceptTools
        onDisabledToolsChange={({ capabilities }) => setCapabilities(capabilities)}
        onAutoAcceptToolsChange={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 1 av 2 aktiva" }));
    const panel = await screen.findByRole("dialog", { name: "Verktyg" });
    const functions = within(panel).getByRole("list", { name: "Funktioner" });
    expect(within(functions).getByRole("switch", { name: "Flödesskisser" })).toBeTruthy();
    expect(
      within(functions).getByRole("switch", {
        name: "Diagram",
        description: /värden och trender/
      })
    ).toBeTruthy();
    expect(
      within(panel).getByRole("switch", {
        name: "Kör anslutna verktyg automatiskt",
        description: /kräver alltid ditt godkännande/
      })
    ).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Alla på" }));
    expect(setSketch).toHaveBeenLastCalledWith(true);
    expect(setCapabilities).toHaveBeenLastCalledWith(new Set());
    fireEvent.click(within(panel).getByRole("button", { name: "Alla av" }));
    expect(setSketch).toHaveBeenLastCalledWith(false);
    expect(setCapabilities).toHaveBeenLastCalledWith(new Set(["charts"]));
    await expectNoAxeViolations(panel);
  });

  it("switches servers and tool approval from the tools popover", async () => {
    const onDisabled = vi.fn();
    renderInChat(<McpHarness onDisabled={onDisabled} />);
    const trigger = screen.getByRole("button", { name: "Verktyg: 1 av 2 aktiva" });
    // The name holds what the pill shows, its label and count, in order (WCAG 2.5.3).
    expectNameToHoldVisibleText(trigger, "Verktyg: 1 av 2 aktiva");
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(trigger);
    const popover = await screen.findByRole("dialog", { name: "Verktyg" });
    expect(trigger.getAttribute("aria-expanded")).toBe("true");

    const diarium = within(popover).getByRole("switch", { name: "Diarium" });
    expect((diarium as HTMLInputElement).checked).toBe(false);
    fireEvent.click(diarium);
    expect(onDisabled).toHaveBeenLastCalledWith(new Set());
    expect(screen.getByRole("button", { name: "Verktyg: 2 av 2 aktiva" })).toBeTruthy();

    fireEvent.click(within(popover).getByRole("button", { name: "Alla av" }));
    expect(onDisabled).toHaveBeenLastCalledWith(new Set(["lou", "diarium"]));

    const auto = within(popover).getByRole("switch", { name: "Kör verktyg automatiskt" });
    expect(auto.getAttribute("aria-describedby")).toBeTruthy();
    fireEvent.click(auto);
    expect(within(popover).getByText("Verktyg körs automatiskt utan godkännande")).toBeTruthy();
    await expectNoAxeViolations(popover);
  });

  it("opens the tools in a bottom sheet on a phone, with its own close button", async () => {
    setViewport("phone");
    renderInChat(<McpHarness />);
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 1 av 2 aktiva" }));
    const sheet = await screen.findByRole("dialog", { name: "Verktyg" });
    expect(sheet.tagName).toBe("DIALOG");
    expect(within(sheet).getByRole("switch", { name: "LOU-register" })).toBeTruthy();
    fireEvent.click(within(sheet).getByRole("button", { name: "Stäng" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Verktyg" })).toBeNull());
    setViewport("desktop");
  });

  it.each([
    ["a phone held sideways", "phone-landscape" as const],
    [
      "a desktop window narrower than a phone's layout",
      { width: 700, height: 900, pointer: "fine" as const }
    ]
  ])("opens in the sheet on %s, as the app lays out a phone", async (_name, viewport) => {
    setViewport(viewport);
    renderInChat(<McpHarness />);
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 1 av 2 aktiva" }));
    expect((await screen.findByRole("dialog", { name: "Verktyg" })).tagName).toBe("DIALOG");
    setViewport("desktop");
  });

  it("keeps the surface it opened on until it closes, and gives focus back to its pill", async () => {
    setViewport({ width: 1024, height: 768, pointer: "fine" });
    renderInChat(<McpHarness />);
    const pill = () => screen.getByRole("button", { name: "Verktyg: 1 av 2 aktiva" });
    fireEvent.click(pill());
    const popover = await screen.findByRole("dialog", { name: "Verktyg" });
    expect(popover.tagName).not.toBe("DIALOG");
    // Narrowed to a phone's layout while open: the popover stays, with its switches.
    act(() => setViewport("phone"));
    expect(screen.getByRole("dialog", { name: "Verktyg" })).toBe(popover);
    fireEvent.keyDown(popover, { key: "Escape" });
    await waitFor(() => expect(pill().getAttribute("aria-expanded")).toBe("false"));

    // The next opening follows the screen it is on now. The pill is clicked, not
    // focused first: Safari leaves focus elsewhere, and the sheet must give it back.
    fireEvent.click(pill());
    const sheet = await screen.findByRole("dialog", { name: "Verktyg" });
    expect(sheet.tagName).toBe("DIALOG");
    fireEvent.click(within(sheet).getByRole("button", { name: "Stäng" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Verktyg" })).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(pill()));
    setViewport("desktop");
  });

  it("sets each tool's icon on its label's line, with a description under it or without", async () => {
    renderInChat(<McpHarness withCapabilities />);
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 2 av 4 aktiva" }));
    const popover = await screen.findByRole("dialog", { name: "Verktyg" });
    // LOU-register and Bildgenerering have a line under the label; the others not.
    for (const name of ["LOU-register", "Diarium", "Webbsökning", "Bildgenerering"]) {
      const label = (within(popover).getByRole("switch", { name }) as HTMLInputElement).labels?.[0];
      expect(label?.querySelector('[aria-hidden="true"]'), name).toBeTruthy();
    }
    await expectNoAxeViolations(popover);
  });

  it("renders every tool unavailable when the model cannot call tools", async () => {
    renderInChat(<McpHarness modelSupportsTools={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 0 av 2 aktiva" }));
    const popover = await screen.findByRole("dialog", { name: "Verktyg" });

    for (const name of ["LOU-register", "Diarium"]) {
      const row = within(popover).getByRole("switch", { name });
      expect(row.hasAttribute("disabled") || row.getAttribute("aria-disabled") === "true").toBe(
        true
      );
      expect((row as HTMLInputElement).checked).toBe(false);
    }
    // The header notice plus one description per row.
    expect(within(popover).getAllByText("Modellen stödjer inte verktygsanrop.")).toHaveLength(3);
    expect(within(popover).queryByRole("button", { name: "Alla av" })).toBeNull();
    expect(within(popover).queryByRole("switch", { name: "Kör verktyg automatiskt" })).toBeNull();
    await expectNoAxeViolations(popover);
  });

  it("lists capabilities as a group of switches above the servers and counts them", async () => {
    const onDisabled = vi.fn();
    const onDisabledCapabilities = vi.fn();
    renderInChat(
      <McpHarness
        withCapabilities
        onDisabled={onDisabled}
        onDisabledCapabilities={onDisabledCapabilities}
      />
    );
    // One available capability on, plus one of two servers.
    fireEvent.click(screen.getByRole("button", { name: "Verktyg: 2 av 4 aktiva" }));
    const popover = await screen.findByRole("dialog", { name: "Verktyg" });

    const groups = within(popover).getAllByRole("list");
    expect(groups.map((group) => group.getAttribute("aria-label"))).toEqual([
      "Funktioner",
      "MCP-servrar"
    ]);
    const web = within(popover).getByRole("switch", { name: "Webbsökning" });
    expect((web as HTMLInputElement).checked).toBe(true);
    fireEvent.click(web);
    expect(onDisabledCapabilities).toHaveBeenLastCalledWith(new Set(["web_search"]));
    expect(screen.getByRole("button", { name: "Verktyg: 1 av 4 aktiva" })).toBeTruthy();

    // Unavailable: off, disabled and described by its reason.
    const image = within(popover).getByRole("switch", { name: "Bildgenerering" });
    expect((image as HTMLInputElement).checked).toBe(false);
    expect(image.hasAttribute("disabled") || image.getAttribute("aria-disabled") === "true").toBe(
      true
    );
    expect(within(popover).getByText("Ingen källa är aktiv.")).toBeTruthy();

    // All on sweeps both groups, skipping what cannot be used.
    fireEvent.click(within(popover).getByRole("button", { name: "Alla på" }));
    expect(onDisabledCapabilities).toHaveBeenLastCalledWith(new Set());
    expect(onDisabled).toHaveBeenLastCalledWith(new Set());
    expect(screen.getByRole("button", { name: "Verktyg: 3 av 4 aktiva" })).toBeTruthy();
    await expectNoAxeViolations(popover);
  });
});

describe("chat dialogs", () => {
  it("shows an MCP source's snippet and returns focus to it", async () => {
    renderInChat(
      <McpSnippetButton
        source={{ key: "mcp-1", title: "Policy -> Avsnitt 4", sourceId: "ref-1" }}
        snippet={{
          uri: "https://intranat.kommun.se/policy",
          content: "Direktupphandling får göras under **700 000 kr**.",
          pageRange: "4, 9",
          section: "Avsnitt 4"
        }}
      />
    );
    const trigger = screen.getByRole("button", { name: "Policy -> Avsnitt 4" });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: "Policy -> Avsnitt 4" });
    expect(within(dialog).getByText(/Direktupphandling får göras/)).toBeTruthy();
    expect(within(dialog).getByText(/sid\. 4, 9/)).toBeTruthy();
    const external = within(dialog).getByRole("link", { name: "Öppna källa" });
    expect(external.getAttribute("href")).toBe("https://intranat.kommun.se/policy");
    await expectNoAxeViolations(dialog);

    fireEvent.click(within(dialog).getByRole("button", { name: "Klar" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  function renderAttachment(name: string, mimetype: string) {
    return renderInChat(
      <ComposerAttachments
        attachments={{
          attachments: [
            {
              key: "a-1",
              fileId: "file-1",
              name,
              size: 2048,
              mimetype,
              uploading: false,
              previewUrl: "blob:preview"
            }
          ],
          removeAttachment: vi.fn()
        }}
      />
    );
  }

  it("previews a composer attachment in a named dialog", async () => {
    renderAttachment("Karta.png", "image/png");
    fireEvent.click(screen.getByRole("button", { name: /^Förhandsvisning: Karta\.png/ }));
    const dialog = await screen.findByRole("dialog", { name: "Karta.png" });
    expect(within(dialog).getByRole("img", { name: "Karta.png" }).getAttribute("src")).toBe(
      "blob:preview"
    );
    await expectNoAxeViolations(dialog);
  });

  it("shows a PDF attachment in a titled frame", async () => {
    renderAttachment("Policy.pdf", "application/pdf");
    fireEvent.click(screen.getByRole("button", { name: /^Förhandsvisning: Policy\.pdf/ }));
    const dialog = await screen.findByRole("dialog", { name: "Policy.pdf" });
    expect(within(dialog).getByTitle("Policy.pdf").getAttribute("src")).toBe("blob:preview");
  });
});
