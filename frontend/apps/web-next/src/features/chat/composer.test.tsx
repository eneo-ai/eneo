// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { IntegrationKnowledge } from "@/features/knowledge/knowledge";
import { makeIntegration } from "@/features/spaces/testing/space-fixture";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { PHONE_VIEWPORT, setViewport } from "@/test/setup-dom";
import { Composer } from "./composer";
import { ChatTools } from "./mcp-controls";
import { ModelReasoningPicker } from "./model-reasoning-picker";
import { partnerKnowledge } from "./partner-knowledge";
import { ReadingContext } from "./reading-context";
import { useAttachments } from "./use-attachments";

afterEach(cleanup);

const partner: ChatPartner = {
  type: "assistant",
  id: "assistant-1",
  name: "Upphandlingsassistenten",
  knowledge: [{ id: "g1", name: "Upphandling", kind: "collection" }]
};

function Harness({
  chatPartner = partner,
  busy = false,
  onSubmit = vi.fn(),
  onStop = vi.fn(),
  initial = "",
  sendBlocked = null,
  unavailable = null,
  knowledge = partner.knowledge,
  knowledgeMode,
  beforeAnswer = false
}: {
  chatPartner?: ChatPartner;
  busy?: boolean;
  onSubmit?: () => void;
  onStop?: () => void;
  initial?: string;
  sendBlocked?: string | null;
  unavailable?: string | null;
  knowledge?: ChatPartner["knowledge"];
  knowledgeMode?: "tool" | "inject";
  beforeAnswer?: boolean;
}) {
  const [value, setValue] = useState(initial);
  const attachments = useAttachments(chatPartner);
  return (
    <Composer
      value={value}
      onChange={setValue}
      onSubmit={onSubmit}
      sendBlocked={sendBlocked}
      unavailable={unavailable}
      busy={busy}
      onStop={onStop}
      label="Fråga Upphandlingsassistenten"
      placeholder="Fråga Upphandlingsassistenten"
      attachments={attachments}
      onOpenFileDialog={vi.fn()}
      knowledge={knowledge}
      knowledgeMode={knowledgeMode}
      beforeAnswer={beforeAnswer}
    />
  );
}

function renderComposer(props: Parameters<typeof Harness>[0] = {}) {
  return renderInApp(<Harness {...props} />);
}

/** The text of the elements a field's aria-describedby points at. */
function descriptionOf(element: Element) {
  return (element.getAttribute("aria-describedby") ?? "")
    .split(" ")
    .filter(Boolean)
    .map((id) => document.getElementById(id)?.textContent ?? "")
    .join(" ");
}

describe("Composer", () => {
  it("is a named textarea with the keyboard hint as its description", () => {
    renderComposer();
    const textarea = screen.getByRole("textbox", { name: "Fråga Upphandlingsassistenten" });
    expect(textarea.tagName).toBe("TEXTAREA");
    expect(descriptionOf(textarea)).toBe(
      "Retur skickar och Skift+Retur ger en ny rad. Kommando+Retur, Ctrl+Retur och Skicka-knappen skickar också."
    );
    // The keys sit on Send's tooltip, not in the footer row, where they crowded it.
    expect(document.querySelector("kbd")).toBeNull();
    expect(screen.getByText("Skicka (Retur). Skift+Retur ger en ny rad.")).toBeTruthy();
  });

  it("does not point a touch screen at keys it does not have in the field's description", () => {
    setViewport(PHONE_VIEWPORT);
    renderComposer();
    const textarea = screen.getByRole("textbox", { name: "Fråga Upphandlingsassistenten" });
    expect(descriptionOf(textarea)).toBe("Retur ger en ny rad. Skicka med Skicka-knappen.");
  });

  it("sends on Return with a keyboard, adds a line on Shift+Return, and still sends on ⌘ or Ctrl+Return and Send", () => {
    const onSubmit = vi.fn();
    renderComposer({ onSubmit, initial: "Hej" });
    const textarea = screen.getByRole("textbox");

    // Shift+Return keeps the textarea's own newline.
    expect(fireEvent.keyDown(textarea, { key: "Enter", shiftKey: true })).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();

    expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(false);
    expect(fireEvent.keyDown(textarea, { key: "Enter", metaKey: true })).toBe(false);
    expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true })).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    expect(onSubmit).toHaveBeenCalledTimes(4);
  });

  it.each(["phone", "tablet-portrait", "tablet-landscape"] as const)(
    "adds a line on Return on a touch screen (%s), where Send and ⌘ or Ctrl+Return send",
    (viewport) => {
      setViewport(viewport);
      const onSubmit = vi.fn();
      renderComposer({ onSubmit, initial: "Hej" });
      const textarea = screen.getByRole("textbox");
      expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(true);
      expect(onSubmit).not.toHaveBeenCalled();
      expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true })).toBe(false);
      expect(onSubmit).toHaveBeenCalledTimes(1);
    }
  );

  it("does not send a word being composed with an input method", () => {
    const onSubmit = vi.fn();
    renderComposer({ onSubmit, initial: "にほん" });
    const textarea = screen.getByRole("textbox");
    // Return that commits a candidate: flagged, or keyCode 229 (Safari, after compositionend).
    for (const ctrlKey of [false, true]) {
      expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey, isComposing: true })).toBe(true);
      expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey, keyCode: 229 })).toBe(true);
    }
    fireEvent.compositionStart(textarea);
    expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(true);
    expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true })).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("says what is missing at the field when Return sends an empty draft, and sends nothing while answering", () => {
    const onSubmit = vi.fn();
    const { unmount } = renderComposer({ onSubmit, initial: "  " });
    const textarea = screen.getByRole("textbox");
    textarea.focus();
    expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(false);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(descriptionOf(textarea)).toContain("Skriv ett meddelande eller bifoga en fil.");
    expect(document.activeElement).toBe(textarea);
    unmount();

    renderComposer({ onSubmit, busy: true, initial: "Nästa fråga" });
    expect(fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" })).toBe(false);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("sends once for a Return that is held down", () => {
    const onSubmit = vi.fn();
    // The text is back while the key is still down: the question was refused at once.
    renderComposer({ onSubmit, initial: "Lång fråga" });
    const textarea = screen.getByRole("textbox");
    expect(fireEvent.keyDown(textarea, { key: "Enter", repeat: true })).toBe(false);
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.keyDown(textarea, { key: "Enter" });
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("only suggests typing when the assistant does not accept files", () => {
    renderComposer({
      chatPartner: {
        ...partner,
        allowedAttachments: { accepted_file_types: [], limit: { max_files: 0, max_size: 0 } }
      }
    });
    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    expect(descriptionOf(screen.getByRole("textbox"))).toContain("Skriv en fråga först.");
  });

  it("keeps Send enabled and says at the field what is missing, with focus in it (decision 44)", async () => {
    const onSubmit = vi.fn();
    renderComposer({ onSubmit });
    const textarea = screen.getByRole("textbox");
    const send = screen.getByRole("button", { name: "Skicka meddelande" });
    expect(send.hasAttribute("disabled")).toBe(false);
    expect(send.getAttribute("aria-disabled")).not.toBe("true");

    fireEvent.click(send);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(textarea);
    expect(textarea.getAttribute("aria-invalid")).toBe("true");
    const missing = "Skriv ett meddelande eller bifoga en fil.";
    expect(descriptionOf(textarea)).toContain(missing);
    // Announced too: the text appears where the user is not looking.
    await waitFor(() =>
      expect(
        [...document.querySelectorAll("[aria-live]")].some((region) =>
          region.textContent?.includes(missing)
        )
      ).toBe(true)
    );

    // Typing clears it.
    fireEvent.change(textarea, { target: { value: "H" } });
    expect(textarea.getAttribute("aria-invalid")).toBeNull();
    expect(descriptionOf(textarea)).not.toContain(missing);
  });

  it("says why it cannot send when the caller blocks it, and keeps the draft", () => {
    const onSubmit = vi.fn();
    renderComposer({ onSubmit, initial: "Lång fråga", sendBlocked: "Du är offline." });
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    act(() => {
      fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(descriptionOf(textarea)).toContain("Du är offline.");
    expect(textarea.value).toBe("Lång fråga");
  });

  it("says from the start that nobody can answer, and does not send, with the draft kept", async () => {
    const onSubmit = vi.fn();
    const { container } = renderComposer({
      onSubmit,
      initial: "Hej",
      unavailable: "Ingen AI-modell tillgänglig."
    });
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    // Read with the field, not as the user's mistake.
    expect(descriptionOf(textarea)).toContain("Ingen AI-modell tillgänglig.");
    expect(textarea.getAttribute("aria-invalid")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(textarea.value).toBe("Hej");
    expect(document.activeElement).toBe(textarea);
    expect(screen.getAllByText("Ingen AI-modell tillgänglig.")).toHaveLength(1);
    await waitFor(() =>
      expect(
        [...document.querySelectorAll("[aria-live]")].some((region) =>
          region.textContent?.includes("Ingen AI-modell tillgänglig.")
        )
      ).toBe(true)
    );
    await expectNoAxeViolations(container);
  });

  it("is one group for the toasts to clear, so Send stays in view while the user types", () => {
    renderComposer();
    const textarea = screen.getByRole("textbox");
    // src/components/ui/toast-lift.ts raises the toasts above the whole group.
    const group = textarea.closest("[data-clear-of-toasts]");
    expect(group).not.toBeNull();
    expect(group?.contains(screen.getByRole("button", { name: "Skicka meddelande" }))).toBe(true);
    expect(group?.contains(screen.getByRole("button", { name: "Bifoga filer" }))).toBe(true);
  });

  it("turns send into a keyboard-reachable stop button while generating", () => {
    const onStop = vi.fn();
    const onSubmit = vi.fn();
    renderComposer({ busy: true, onStop, onSubmit, initial: "Nästa fråga" });
    const stop = screen.getByRole("button", { name: "Stoppa generering" });
    expect(stop.hasAttribute("disabled")).toBe(false);
    fireEvent.click(stop);
    expect(onStop).toHaveBeenCalled();
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", ctrlKey: true });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("shows the knowledge and attach pills and only the reminder to check sources", () => {
    renderComposer();
    expect(screen.getByRole("button", { name: /Kunskap: Upphandling/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Bifoga filer" })).toBeTruthy();
    expect(screen.getByText("Kontrollera viktiga uppgifter mot källorna.")).toBeTruthy();
    expect(screen.queryByText(/Data behandlas inom er infrastruktur/)).toBeNull();
  });

  it("hides the note before the first answer but keeps its room, so the docked field stays put", () => {
    renderComposer({ beforeAnswer: true });
    const note = screen.getByText(/Kontrollera viktiga uppgifter/);
    expect(note.className).toContain("invisible");
    expect(note.getAttribute("aria-hidden")).toBe("true");
  });

  it("keeps the advice to check an answer on a phone", () => {
    setViewport("phone");
    renderComposer();
    expect(screen.getByText(/Kontrollera viktiga uppgifter/)).toBeTruthy();
  });

  it("gives the note's room to the conversation while a phone's reader writes", async () => {
    setViewport(PHONE_VIEWPORT);
    renderComposer();
    const field = screen.getByRole("textbox");
    const note = screen.getByText(/Kontrollera viktiga uppgifter/);

    act(() => field.focus());
    // Not during the tap itself: Send stays under the finger until the click.
    expect(note.className).not.toContain("phone:hidden");
    await waitFor(() => expect(note.className).toContain("phone:hidden"));

    act(() => field.blur());
    expect(note.className).toContain("phone:hidden");
    await waitFor(() => expect(note.className).not.toContain("phone:hidden"));
  });

  it("keeps the note while writing with a mouse and a keyboard", async () => {
    renderComposer();
    act(() => screen.getByRole("textbox").focus());
    await act(() => new Promise((resolve) => setTimeout(resolve, 5)));
    expect(screen.getByText(/Kontrollera viktiga uppgifter/).className).not.toContain("hidden");
  });

  describe("while the reader is back in the conversation", () => {
    function renderReading(props: Parameters<typeof Harness>[0] = {}) {
      const stopReading = vi.fn();
      const view = renderInApp(
        <ReadingContext value={{ isReading: true, stopReading }}>
          <Harness {...props} />
        </ReadingContext>
      );
      const isOneRow = () => screen.getByRole("textbox").className.includes("phone:h-7");
      return { ...view, stopReading, isOneRow };
    }

    it("is one row on a phone, whole again once the reader writes in it", async () => {
      setViewport(PHONE_VIEWPORT);
      const { container, stopReading, isOneRow } = renderReading({ initial: "Hej" });
      expect(isOneRow()).toBe(true);
      const note = screen.getByText(/Kontrollera viktiga uppgifter/);
      expect(note.className).toContain("phone:hidden");
      await expectNoAxeViolations(container);

      act(() => screen.getByRole("textbox").focus());
      // Not during the tap itself: Send stays under the finger until the click.
      expect(isOneRow()).toBe(true);
      expect(stopReading).not.toHaveBeenCalled();
      await waitFor(() => expect(isOneRow()).toBe(false));
      expect(stopReading).toHaveBeenCalledTimes(1);
    });

    it("stays whole with a mouse and a keyboard", () => {
      expect(renderReading().isOneRow()).toBe(false);
    });

    it.each([
      ["the context is full", { sendBlocked: "Kontexten är full" }],
      ["no model can answer", { unavailable: "Ingen modell" }]
    ])("stays whole when %s", (_, props) => {
      setViewport(PHONE_VIEWPORT);
      expect(renderReading(props).isOneRow()).toBe(false);
    });

    it("says why an empty question cannot be sent, whole again", () => {
      setViewport(PHONE_VIEWPORT);
      const { isOneRow } = renderReading();
      fireEvent.click(screen.getByRole("button", { name: "Skicka meddelande" }));
      expect(isOneRow()).toBe(false);
      expect(descriptionOf(screen.getByRole("textbox"))).toContain("Skriv");
    });
  });

  it("has no axe violations", async () => {
    const { container } = renderComposer({ initial: "Hej" });
    await expectNoAxeViolations(container);
  });
});

it.each([
  ["inject", "Innehåll från dessa källor infogas i varje meddelande."],
  ["tool", "Assistenten söker i dessa källor när frågan kräver det."]
] as const)("explains the configured knowledge mode: %s", async (mode, hint) => {
  renderInApp(<Harness knowledgeMode={mode} />);
  fireEvent.click(screen.getByRole("button", { name: /Kunskap: Upphandling/ }));
  expect(await screen.findByText(hint)).toBeTruthy();
});

describe("knowledge from SharePoint", () => {
  const sharePoint = makeIntegration({ name: "Styrdokument" }) as unknown as IntegrationKnowledge;

  it("is named in the composer of an assistant that has no other knowledge", () => {
    renderComposer({ knowledge: partnerKnowledge({ integration_knowledge_list: [sharePoint] }) });
    expect(screen.getByRole("button", { name: "Kunskap: Styrdokument" })).toBeTruthy();
  });

  it("is listed after collections and websites, each with its kind and name", async () => {
    renderComposer({
      knowledge: partnerKnowledge({
        groups: [{ id: "g1", name: "Upphandling" }],
        websites: [{ id: "w1", name: null, url: "https://www.riksdagen.se" }],
        integration_knowledge_list: [sharePoint]
      })
    });
    fireEvent.click(screen.getByRole("button", { name: "Kunskap: Upphandling +2" }));
    const popover = await screen.findByRole("dialog", { name: "Kunskap som assistenten söker i" });
    const sources = within(popover).getAllByRole("listitem");
    // The kind is an icon to the eye, so it is there in words for a screen reader.
    expect(sources.map((source) => source.textContent)).toEqual([
      "Samling: Upphandling",
      "Webbplats: https://www.riksdagen.se",
      "SharePoint: Styrdokument"
    ]);
    expect(sources[2]!.querySelector("img")?.getAttribute("src")).toBe(
      "/integration-logos/sharepoint.png"
    );
    await expectNoAxeViolations(document.body);
  });
});

describe("Composer panels", () => {
  const models = [
    { id: "m-1", name: "m-1", nickname: "Modell Ett" },
    { id: "m-2", name: "m-2", nickname: "Modell Två" }
  ] as Schema<"CompletionModelPublic">[];

  function PanelHarness({ withKnowledge = false }: { withKnowledge?: boolean }) {
    const [value, setValue] = useState("");
    const attachments = useAttachments(partner);
    return (
      <Composer
        value={value}
        onChange={setValue}
        onSubmit={vi.fn()}
        busy={false}
        onStop={vi.fn()}
        label="Fråga Upphandlingsassistenten"
        placeholder="Fråga Upphandlingsassistenten"
        attachments={attachments}
        onOpenFileDialog={vi.fn()}
        knowledge={withKnowledge ? partner.knowledge : undefined}
        tools={
          <ChatTools
            servers={[{ id: "lou", name: "LOU-register", description: null, icon_url: null }]}
            autoAcceptTools={false}
            onDisabledServerIdsChange={vi.fn()}
            onAutoAcceptToolsChange={vi.fn()}
          />
        }
        modelSelector={
          <ModelReasoningPicker
            assistantId="assistant-composer"
            models={models}
            selectedId="m-2"
            storedLevel={null}
            policyDefaultLevel={null}
            onSave={() => Promise.resolve()}
          />
        }
      />
    );
  }

  /** What a browser does for a key or a click on a control: focus it, then click it. */
  function press(control: HTMLElement, key?: string) {
    if (key) fireEvent.keyDown(control, { key });
    control.focus();
    fireEvent.click(control);
  }

  it("keeps each panel's popover beside its pill in the tools group, where `composer-crowded:` counts them", () => {
    renderInApp(<PanelHarness withKnowledge />);
    const tools = document.querySelector("[data-composer-tools]");
    // Kunskap and Verktyg. A third panel (Skills) is what the variant in globals.css waits for:
    // `.group/composer:has([data-composer-tools] > [popover] ~ [popover] ~ [popover])`.
    expect(
      [...(tools?.children ?? [])].filter((child) => child.hasAttribute("popover"))
    ).toHaveLength(2);
    expect(tools?.closest(".group\\/composer")).toBeTruthy();
  });

  it("keeps focus on a control chosen in a panel, by arrow key or click, not in the field", async () => {
    renderInApp(<PanelHarness />);
    fireEvent.click(screen.getByRole("button", { name: "Chattmodell: Modell Två" }));
    const models = await screen.findByRole("dialog", { name: "Chattmodell" });
    // The popover's own first focus lands on the chosen model, not on the first row.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(models).getByRole("radio", { name: /Modell Två/, checked: true })
      )
    );
    // An arrow key moves the focus to the next model, and it stays there.
    fireEvent.keyDown(document.activeElement!, { key: "ArrowUp" });
    expect(document.activeElement).toBe(within(models).getByRole("radio", { name: /Modell Ett/ }));
    // A click on a control in the panel: its details take the focus, not the field.
    press(within(models).getByRole("button", { name: "Mer om Modell Ett" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(models).getByRole("group", { name: "Om Modell Ett" })
      )
    );
    fireEvent.keyDown(models, { key: "Escape" });

    fireEvent.click(screen.getByRole("button", { name: /^Verktyg/ }));
    const tools = await screen.findByRole("dialog", { name: "Verktyg" });
    await waitFor(() => expect(tools.contains(document.activeElement)).toBe(true));
    const lou = within(tools).getByRole("switch", { name: "LOU-register" });
    press(lou);
    expect(document.activeElement).toBe(lou);
  });
});
