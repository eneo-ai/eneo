// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { createRef, useState, type Ref } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Schema } from "@/lib/api/models";
import type { ChatPartner } from "@/lib/chat/types";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import { PHONE_VIEWPORT, setViewport } from "@/test/setup-dom";
import { Composer, type ComposerHandle } from "./composer";
import { ChatTools } from "./mcp-controls";
import { ModelReasoningPicker } from "./model-reasoning-picker";
import { useAttachments } from "./use-attachments";

afterEach(cleanup);

const partner: ChatPartner = {
  type: "assistant",
  id: "assistant-1",
  name: "Upphandlingsassistenten",
  knowledge: [{ id: "g1", name: "Upphandling", kind: "collection" }]
};

function Harness({
  busy = false,
  cancelSendLabel,
  onSubmit = vi.fn(),
  onStop = vi.fn(),
  initial = "",
  sendBlocked = null,
  unavailable = null,
  inputRef,
  references = Boolean(inputRef),
  knowledgeMode,
  beforeAnswer = false
}: {
  busy?: boolean;
  cancelSendLabel?: string;
  onSubmit?: () => void;
  onStop?: () => void;
  initial?: string;
  sendBlocked?: string | null;
  unavailable?: string | null;
  inputRef?: Ref<ComposerHandle>;
  references?: boolean;
  knowledgeMode?: "tool" | "inject";
  beforeAnswer?: boolean;
}) {
  const [value, setValue] = useState(initial);
  const attachments = useAttachments(partner);
  return (
    <Composer
      value={value}
      onChange={setValue}
      onSubmit={onSubmit}
      sendBlocked={sendBlocked}
      unavailable={unavailable}
      busy={busy}
      cancelSendLabel={cancelSendLabel}
      onStop={onStop}
      label="Fråga Upphandlingsassistenten"
      placeholder="Fråga Upphandlingsassistenten"
      attachments={attachments}
      onOpenFileDialog={vi.fn()}
      knowledge={partner.knowledge}
      inputRef={inputRef}
      triggers={references ? [] : undefined}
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
  it("is a named multi-line text field with the keyboard hint as its description", () => {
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

  it("keeps the same Return keys in the reference input, with a keyboard and on a touch screen", () => {
    const onSubmit = vi.fn();
    const { unmount } = renderComposer({
      onSubmit,
      initial: "Hej",
      inputRef: createRef<ComposerHandle>()
    });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", shiftKey: true });
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(onSubmit).toHaveBeenCalledOnce();
    unmount();

    setViewport("phone");
    renderComposer({ onSubmit, initial: "Hej", inputRef: createRef<ComposerHandle>() });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(onSubmit).toHaveBeenCalledOnce();
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", ctrlKey: true });
    expect(onSubmit).toHaveBeenCalledTimes(2);
  });

  it.each([false, true])(
    "keeps a separate draft when Return repeats after focus moves to the composer (references: %s)",
    (references) => {
      const onSubmit = vi.fn();
      renderComposer({ onSubmit, initial: "Nästa fråga", references });
      const field = screen.getByRole("textbox");
      field.focus();
      for (const ctrlKey of [false, true]) {
        expect(fireEvent.keyDown(field, { key: "Enter", ctrlKey, repeat: true })).toBe(false);
      }
      expect(onSubmit).not.toHaveBeenCalled();
      fireEvent.keyDown(field, { key: "Enter" });
      expect(onSubmit).toHaveBeenCalledOnce();
    }
  );

  it("uses the browser's line break at the caret in the reference input", () => {
    const onSubmit = vi.fn();
    renderComposer({ onSubmit, initial: "Rad 1", inputRef: createRef<ComposerHandle>() });
    const insert = vi.fn(() => true);
    // jsdom has no editing commands. A browser keeps the caret and undo stack.
    Object.defineProperty(document, "execCommand", { configurable: true, value: insert });
    try {
      const field = screen.getByRole("textbox");
      field.focus();
      fireEvent.keyDown(field, { key: "Enter", shiftKey: true });
      expect(insert).toHaveBeenCalledWith("insertLineBreak", false, undefined);
      expect(onSubmit).not.toHaveBeenCalled();
    } finally {
      Reflect.deleteProperty(document, "execCommand");
    }
  });

  it.each([false, true])(
    "does not send a word being composed with an input method (references: %s)",
    (references) => {
      const onSubmit = vi.fn();
      renderComposer({
        onSubmit,
        initial: "にほん",
        inputRef: references ? createRef<ComposerHandle>() : undefined
      });
      const textarea = screen.getByRole("textbox");
      // Return that commits a candidate: flagged, or keyCode 229 (Safari, after compositionend).
      for (const ctrlKey of [false, true]) {
        expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey, isComposing: true })).toBe(
          true
        );
        expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey, keyCode: 229 })).toBe(true);
      }
      fireEvent.compositionStart(textarea);
      // The reference input also keeps Astryx's own Return from sending meanwhile.
      expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(!references);
      expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true })).toBe(!references);
      expect(onSubmit).not.toHaveBeenCalled();
      fireEvent.compositionEnd(textarea);
      fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
      expect(onSubmit).toHaveBeenCalledOnce();
    }
  );

  it("says what is missing at the field when Return sends an empty draft, and sends nothing while answering", () => {
    const onSubmit = vi.fn();
    const { unmount } = renderComposer({ onSubmit });
    const textarea = screen.getByRole("textbox");
    textarea.focus();
    expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(false);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(descriptionOf(textarea)).toContain("Skriv en fråga först.");
    expect(document.activeElement).toBe(textarea);
    unmount();

    renderComposer({ onSubmit, busy: true, initial: "Nästa fråga" });
    expect(fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" })).toBe(false);
    expect(onSubmit).not.toHaveBeenCalled();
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
    expect(descriptionOf(textarea)).toContain("Skriv en fråga först.");
    // Announced too: the text appears where the user is not looking.
    await waitFor(() =>
      expect(
        [...document.querySelectorAll("[aria-live]")].some((region) =>
          region.textContent?.includes("Skriv en fråga först.")
        )
      ).toBe(true)
    );

    // Typing clears it.
    fireEvent.change(textarea, { target: { value: "H" } });
    expect(textarea.getAttribute("aria-invalid")).toBeNull();
    expect(descriptionOf(textarea)).not.toContain("Skriv en fråga först.");
  });

  it("says why it cannot send when the caller blocks it, and keeps the draft", () => {
    const onSubmit = vi.fn();
    renderComposer({ onSubmit, initial: "Lång fråga", sendBlocked: "Konversationen är full." });
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    act(() => {
      fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
    });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(descriptionOf(textarea)).toContain("Konversationen är full.");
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

  it.each([true, false])("reserves the draft only until dispatch (references %s)", (references) => {
    const onStop = vi.fn();
    const view = renderComposer({
      busy: true,
      cancelSendLabel: "Stoppa och ändra",
      references,
      onStop
    });
    const field = screen.getByRole("textbox");
    expect(descriptionOf(field)).toContain("Väntar på att skicka");
    expect(screen.queryByRole("button", { name: "Bifoga filer" })).toBeNull();
    if (references) expect(field.getAttribute("contenteditable")).toBe("false");
    else expect((field as HTMLTextAreaElement).readOnly).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Stoppa och ändra" }));
    expect(onStop).toHaveBeenCalledOnce();

    view.rerender(<Harness busy references={references} />);
    expect(screen.getByRole("textbox")).toBe(field);
    if (references) expect(field.getAttribute("contenteditable")).toBe("true");
    else expect((field as HTMLTextAreaElement).readOnly).toBe(false);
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

  it("keeps the source reminder without making a claim about processing location", () => {
    renderComposer();
    expect(screen.getByRole("button", { name: /Kunskap: Upphandling/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Bifoga filer" })).toBeTruthy();
    const note = screen.getByText("Kontrollera viktiga uppgifter mot källorna.");
    expect(note.querySelector("svg")).toBeNull();
    expect(screen.queryByText(/Data behandlas inom er infrastruktur/)).toBeNull();
  });

  it("appends a full request without replacing a selection in the plain textarea", () => {
    const inputRef = createRef<ComposerHandle>();
    renderComposer({ inputRef, references: false, initial: "Behåll detta." });
    const field = screen.getByRole<HTMLTextAreaElement>("textbox");
    field.select();
    act(() => {
      inputRef.current!.startLineAtEnd();
      inputRef.current!.insertText("Min fråga");
    });
    expect(field.value).toBe("Behåll detta.\nMin fråga");
    expect(field.selectionStart).toBe(field.value.length);
    expect(document.activeElement).toBe(field);
  });

  it("writes on the blank line left by Shift+Enter just like ordinary typing", () => {
    const inputRef = createRef<ComposerHandle>();
    renderComposer({ inputRef });
    const field = screen.getByRole("textbox");
    // Chromium and WebKit keep a separate newline for the trailing caret.
    // Editing a longer draft can also leave an empty text node after it.
    field.replaceChildren("Min text", "\n", "\n", "");
    act(() => {
      inputRef.current!.startLineAtEnd();
      inputRef.current!.insertText("Min fråga");
    });
    expect(field.textContent).toBe("Min text\nMin fråga");
  });

  it("reveals the appended line after pending scrolling and respects the next wheel gesture", async () => {
    const inputRef = createRef<ComposerHandle>();
    renderComposer({ inputRef });
    const field = screen.getByRole("textbox");
    Object.defineProperties(field, { clientHeight: { value: 100 }, scrollHeight: { value: 500 } });
    const append = () => {
      inputRef.current!.startLineAtEnd();
      inputRef.current!.insertText("Min fråga");
    };
    act(append);
    await waitFor(() => expect(field.scrollTop).toBeGreaterThanOrEqual(400));
    field.scrollTop = 30;
    fireEvent(field, new Event("scrollend"));
    expect(field.scrollTop).toBeGreaterThanOrEqual(400);

    field.scrollTop = 0;
    act(append);
    await waitFor(() => expect(field.scrollTop).toBeGreaterThanOrEqual(400));
    fireEvent.wheel(field, { deltaY: -120 });
    field.scrollTop = 280;
    fireEvent(field, new Event("scrollend"));
    expect(field.scrollTop).toBe(280);
  });

  it("counts a pill put in from outside as content: placeholder gone, Send enabled", () => {
    const ref = createRef<ComposerHandle>();
    renderInApp(<Harness inputRef={ref} />);
    const textbox = screen.getByRole("textbox");
    expect(textbox.parentElement?.textContent).toContain("Fråga Upphandlingsassistenten");
    act(() => {
      ref.current?.insertToken({ value: "{{step_1.output.text}}", render: () => <b>pill</b> });
    });
    expect(
      textbox.querySelector("[data-astryx-token-value]")?.getAttribute("data-astryx-token-value")
    ).toBe("{{step_1.output.text}}");
    expect(textbox.parentElement?.textContent).not.toContain("Fråga Upphandlingsassistenten");
    expect(screen.getByRole("button", { name: "Skicka meddelande" }).hasAttribute("disabled")).toBe(
      false
    );
  });

  it("hides the note before the first answer but keeps its room, so the docked field stays put", () => {
    renderComposer({ beforeAnswer: true });
    const note = screen.getByText("Kontrollera viktiga uppgifter mot källorna.");
    expect(note.className).toContain("invisible");
    expect(note.getAttribute("aria-hidden")).toBe("true");
  });

  it("keeps the advice to check an answer on a phone", () => {
    setViewport("phone");
    renderComposer();
    expect(screen.getByText(/Kontrollera viktiga uppgifter/)).toBeTruthy();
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
            onDisabledToolsChange={vi.fn()}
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
