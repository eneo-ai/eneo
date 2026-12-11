// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Schema } from "@/lib/api/models";
import { expectNameToHoldVisibleText, expectNoAxeViolations } from "@/test/axe";
import { flushAnnouncements, recordAnnouncements, renderInApp } from "@/test/render";
import { reportResize, setViewport } from "@/test/setup-dom";
import {
  ModelReasoningPicker,
  type ModelReasoningChange,
  type ModelReasoningPickerProps
} from "./model-reasoning-picker";

type CompletionModel = Schema<"CompletionModelPublic">;

function model(overrides: Partial<CompletionModel>): CompletionModel {
  return {
    id: "model",
    name: "model",
    max_input_tokens: 128_000,
    max_output_tokens: 4_096,
    is_deprecated: false,
    vision: false,
    reasoning: false,
    supports_tool_calling: false,
    ...overrides
  } as CompletionModel;
}

const MODELS = [
  model({
    id: "model-a",
    name: "model-a",
    nickname: "Modell A",
    org: "Leverantör A",
    reasoning: true,
    supported_model_kwargs: {
      reasoning_effort: { supported: true, control: "select", options: ["low", "medium", "high"] }
    }
  }),
  model({
    id: "model-b",
    name: "model-b",
    nickname: "Modell B",
    org: "Leverantör B",
    description: "För långa dokument och avtal.",
    hosting: "swe",
    vision: true,
    supports_tool_calling: true,
    input_cost_per_token: "0.000002",
    output_cost_per_token: "0.000006"
  })
];

/** Enough models for the search and the vendors' headings. */
const MANY = [
  ...MODELS,
  ...Array.from({ length: 6 }, (_, index) =>
    model({ id: `extra-${index}`, name: `extra-${index}`, org: "Annan" })
  )
];

afterEach(() => {
  cleanup();
  setViewport("desktop");
});

/** A choice still saving outlives the picker, per assistant: each render has its own. */
let renders = 0;
const anotherAssistant = () => `assistant-${++renders}`;

function renderPicker(props: Partial<ModelReasoningPickerProps> = {}) {
  const onSave = vi.fn<(change: ModelReasoningChange) => Promise<void>>(() => Promise.resolve());
  renderInApp(
    <ModelReasoningPicker
      assistantId={anotherAssistant()}
      models={MODELS}
      selectedId="model-a"
      storedLevel={null}
      policyDefaultLevel="medium"
      onSave={onSave}
      {...props}
    />
  );
  return { onSave };
}

const modelPill = () => screen.getByRole("button", { name: /^Chattmodell: / });
const levelPill = () => screen.getByRole("button", { name: /^Resonemangsnivå: / });
const modelPanel = () => screen.queryByRole("dialog", { name: "Chattmodell" });
const levelPanel = () => screen.queryByRole("dialog", { name: "Resonemangsnivå" });

/** The model pill's panel: its menu beside the pill, or a phone's sheet. */
async function openPanel(name: string | RegExp = /^Chattmodell: /) {
  fireEvent.click(screen.getByRole("button", { name }));
  return screen.findByRole("dialog", { name: "Chattmodell" });
}

async function openLevels() {
  fireEvent.click(levelPill());
  return screen.findByRole("dialog", { name: "Resonemangsnivå" });
}

describe("ModelReasoningPicker", () => {
  describe("the pills", () => {
    it("shows the model and the level as two pills, each named by what it shows", () => {
      renderPicker();
      expectNameToHoldVisibleText(modelPill(), "Chattmodell: Modell A");
      expect(modelPill().getAttribute("aria-label")).toBe("Chattmodell: Modell A");
      // Following the organisation's level.
      expectNameToHoldVisibleText(levelPill(), "Resonemangsnivå: Standard");
      expect(levelPill().getAttribute("aria-label")).toBe("Resonemangsnivå: Standard");
      cleanup();

      renderPicker({ storedLevel: "high" });
      // The level has its own pill: the model's says the model alone.
      expect(modelPill().getAttribute("aria-label")).toBe("Chattmodell: Modell A");
      expectNameToHoldVisibleText(levelPill(), "Resonemangsnivå: Hög");
      expect(levelPill().getAttribute("aria-label")).toBe("Resonemangsnivå: Hög");
    });

    it("has no level pill where the policy does not let people choose the level", async () => {
      renderPicker({ levelConfigurable: false, storedLevel: "high" });
      expect(screen.queryByRole("button", { name: /^Resonemangsnivå/ })).toBeNull();
      expect(modelPill().getAttribute("aria-label")).toBe("Chattmodell: Modell A");
      cleanup();

      setViewport("phone");
      renderPicker({ levelConfigurable: false, storedLevel: "high" });
      expect(modelPill().getAttribute("aria-label")).toBe("Chattmodell: Modell A");
      const sheet = await openPanel();
      expect(within(sheet).queryByText("Resonemangsnivå")).toBeNull();
    });

    it("is one pill on a phone, where the logo stands for the model and a chosen level stays in view", () => {
      setViewport("phone");
      renderPicker({ storedLevel: "high" });
      expect(screen.queryByRole("button", { name: /^Resonemangsnivå/ })).toBeNull();
      const name = "Chattmodell: Modell A, Hög resonemangsnivå";
      const pill = screen.getByRole("button", { name });
      expectNameToHoldVisibleText(pill, name);
      // Tailwind's phone classes do not apply in the test DOM, so the classes are the evidence.
      expect(within(pill).getByText("Modell A").className).toMatch(/max-sm:sr-only/);
      expect(within(pill).getByText("Hög").className).not.toMatch(/sr-only/);
    });

    it("turns the gauge's needle with the level the model is asked for", async () => {
      const needle = (within_: HTMLElement) => within_.querySelector<SVGElement>("[data-needle]")!;
      // No level of one's own: the organisation's, medium, straight up.
      renderPicker();
      expect(needle(levelPill()).style.transform).toBe("rotate(0deg)");
      expect(needle(levelPill()).getAttribute("class")).not.toMatch(/opacity-0/);

      fireEvent.click(within(await openLevels()).getByRole("radio", { name: "Hög" }));
      expect(needle(levelPill()).style.transform).toBe("rotate(45deg)");
      await waitFor(() => expect(levelPanel()).toBeNull());
      fireEvent.click(within(await openLevels()).getByRole("radio", { name: "Låg" }));
      expect(needle(levelPill()).style.transform).toBe("rotate(-45deg)");
      // The picture repeats the pill's text.
      expect(levelPill().querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
      cleanup();

      // Nobody has set a level, or the model has none: no level is sent, and there is no needle.
      renderPicker({ policyDefaultLevel: null });
      expect(needle(levelPill()).getAttribute("class")).toMatch(/opacity-0/);
      cleanup();
      renderPicker({ selectedId: "model-b", storedLevel: "high" });
      expect(needle(levelPill()).getAttribute("class")).toMatch(/opacity-0/);
    });

    it("keeps the level's pill for a model without levels, and its menu says why", async () => {
      renderPicker({ selectedId: "model-b", storedLevel: "high" });
      // A stored level the model does not offer is not in force.
      expectNameToHoldVisibleText(levelPill(), "Resonemangsnivå: inga nivåer");
      const panel = await openLevels();
      expect(within(panel).queryByRole("radiogroup")).toBeNull();
      expect(within(panel).getByText("Den här modellen har inga resonemangsnivåer.")).toBeTruthy();
    });
  });

  describe("the model menu", () => {
    it("saves a chosen model at once and closes", async () => {
      const { onSave } = renderPicker();
      const panel = await openPanel();
      const models = within(panel).getByRole("radiogroup", { name: "Chattmodell" });
      expect(within(models).getByRole("radio", { name: "Modell A", checked: true })).toBeTruthy();
      await expectNoAxeViolations(panel);

      fireEvent.click(within(models).getByRole("radio", { name: "Modell B" }));
      // Closing saves it there and then, not after the rest; the pill shows it while it saves.
      expect(onSave.mock.calls).toEqual([[{ modelId: "model-b" }]]);
      expect(modelPill().getAttribute("aria-label")).toBe("Chattmodell: Modell B");
      await waitFor(() => expect(modelPanel()).toBeNull());
    });

    it("closes without a save when the model already in use is chosen", async () => {
      const { onSave } = renderPicker();
      const panel = await openPanel();
      fireEvent.click(within(panel).getByRole("radio", { name: "Modell A" }));
      await waitFor(() => expect(modelPanel()).toBeNull());
      expect(onSave).not.toHaveBeenCalled();
    });

    it("moves between the models with the arrow keys without choosing one", async () => {
      const { onSave } = renderPicker();
      const panel = await openPanel();
      const chosen = within(panel).getByRole("radio", { name: "Modell A" });
      const other = within(panel).getByRole("radio", { name: "Modell B" });
      // The chosen model is the list's one tab stop.
      expect(chosen.tabIndex).toBe(0);
      expect(other.tabIndex).toBe(-1);

      chosen.focus();
      fireEvent.keyDown(chosen, { key: "ArrowDown" });
      expect(document.activeElement).toBe(other);
      expect(other.getAttribute("aria-checked")).toBe("false");
      expect(chosen.getAttribute("aria-checked")).toBe("true");
      // The tab stop follows the focus, for the row's info button too.
      expect(other.tabIndex).toBe(0);
      expect(within(panel).getByRole("button", { name: "Mer om Modell B" }).tabIndex).toBe(0);
      expect(within(panel).getByRole("button", { name: "Mer om Modell A" }).tabIndex).toBe(-1);
      expect(onSave).not.toHaveBeenCalled();
      expect(modelPanel()).not.toBeNull();
    });

    it("starts with focus on the chosen model, wherever it is in the list", async () => {
      const third = model({ id: "model-c", name: "model-c", nickname: "Modell C", org: "Tredje" });
      renderPicker({ models: [...MODELS, third], selectedId: "model-c" });
      const panel = await openPanel();
      await waitFor(() =>
        expect(document.activeElement).toBe(within(panel).getByRole("radio", { name: "Modell C" }))
      );
    });

    it("marks the organisation's default model", async () => {
      renderPicker({ models: [MODELS[0]!, { ...MODELS[1]!, is_org_default: true }] });
      const panel = await openPanel();
      expect(within(panel).getByRole("radio", { name: "Modell B Förvald" })).toBeTruthy();
    });

    it("has no search for a short list, and finds a model by name or provider in a long one", async () => {
      renderPicker();
      const short = await openPanel();
      expect(within(short).queryByLabelText("Sök modeller och leverantörer")).toBeNull();
      expect(within(short).queryByRole("group")).toBeNull();
      cleanup();

      renderPicker({ models: MANY });
      const panel = await openPanel();
      // A long list is read by vendor.
      const vendor = within(panel).getByRole("group", { name: "Leverantör B" });
      expect(within(vendor).getAllByRole("radio")).toHaveLength(1);
      await expectNoAxeViolations(panel);

      fireEvent.change(within(panel).getByLabelText("Sök modeller och leverantörer"), {
        target: { value: "leverantör b" }
      });
      const models = within(panel).getByRole("radiogroup", { name: "Chattmodell" });
      expect(within(models).getAllByRole("radio")).toHaveLength(1);
      fireEvent.change(within(panel).getByLabelText("Sök modeller och leverantörer"), {
        target: { value: "saknas" }
      });
      expect(within(panel).getByText("Inga modeller hittades")).toBeTruthy();
    });

    it("says how many models a search finds, and when it finds none", async () => {
      const said = recordAnnouncements();
      renderPicker({ models: MANY });
      const panel = await openPanel();
      const search = within(panel).getByLabelText("Sök modeller och leverantörer");
      fireEvent.change(search, { target: { value: "leverantör b" } });
      await flushAnnouncements();
      fireEvent.change(search, { target: { value: "saknas" } });
      await flushAnnouncements();
      expect(said).toEqual(["1 modell hittad", "Inga modeller hittades"]);
    });

    it("brings the chosen model into view as the panel opens", async () => {
      const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
      try {
        const more = Array.from({ length: 8 }, (_, index) =>
          model({ id: `extra-${index}`, name: `extra-${index}`, org: "Annan" })
        );
        renderPicker({ models: [...more, ...MODELS], selectedId: "model-b" });
        const panel = await openPanel();
        const chosen = within(panel).getByRole("radio", { name: /Modell B/, checked: true });
        await waitFor(() =>
          expect(
            scrolled.mock.contexts.some((element) => (element as Element).contains(chosen))
          ).toBe(true)
        );
      } finally {
        scrolled.mockRestore();
      }
    });

    it("fits the panel between the window's top margin and its pill, also over the chat's header", async () => {
      renderInApp(
        <div id="chat-panel-chat">
          <ModelReasoningPicker
            assistantId={anotherAssistant()}
            models={MODELS}
            selectedId="model-a"
            storedLevel={null}
            policyDefaultLevel={null}
            onSave={vi.fn()}
          />
        </div>
      );
      // The chat's panel starts under its header, 117 px down; the pill is 400 px down.
      vi.spyOn(
        document.getElementById("chat-panel-chat")!,
        "getBoundingClientRect"
      ).mockReturnValue(DOMRect.fromRect({ x: 0, y: 117, width: 1000, height: 700 }));
      const pill = vi
        .spyOn(modelPill(), "getBoundingClientRect")
        .mockReturnValue(DOMRect.fromRect({ x: 600, y: 400, width: 160, height: 32 }));
      const panel = await openPanel();
      const fitted = panel.querySelector<HTMLElement>("[style*='max-height']")!;
      // 400 less the window's 16 px margin and the popover's 28 px of gap and padding: a list
      // that fits there never scrolls, even where the panel then covers the header.
      expect(fitted.style.maxHeight).toBe("356px");

      // The page around the composer settles while the panel is open (a list or the context
      // meter comes in) and the pill moves 16 px up: the room shrinks with it.
      pill.mockReturnValue(DOMRect.fromRect({ x: 600, y: 384, width: 160, height: 32 }));
      act(() => reportResize(document.getElementById("chat-panel-chat")!, { height: 716 }));
      expect(fitted.style.maxHeight).toBe("340px");

      // A model's details are kept within the same room.
      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell B" }));
      expect(within(panel).getByRole("group", { name: "Om Modell B" }).style.maxHeight).toBe(
        "340px"
      );
    });
  });

  describe("a model's details", () => {
    it("opens beside the list without choosing the model, and Escape closes them before the menu", async () => {
      const { onSave } = renderPicker();
      const panel = await openPanel();
      const info = within(panel).getByRole("button", { name: "Mer om Modell B" });
      expect(info.getAttribute("aria-expanded")).toBe("false");

      fireEvent.click(info);
      const details = within(panel).getByRole("group", { name: "Om Modell B" });
      expect(info.getAttribute("aria-expanded")).toBe("true");
      expect(info.getAttribute("aria-controls")).toBe(details.id);
      // The details follow the whole list in the page: focus goes to them.
      await waitFor(() => expect(document.activeElement).toBe(details));
      expect(within(panel).getByRole("radio", { name: "Modell A", checked: true })).toBeTruthy();
      expect(onSave).not.toHaveBeenCalled();
      await expectNoAxeViolations(panel);

      fireEvent.keyDown(details, { key: "Escape" });
      expect(within(panel).queryByRole("group", { name: "Om Modell B" })).toBeNull();
      expect(document.activeElement).toBe(info);
      expect(modelPanel()).not.toBeNull();

      fireEvent.keyDown(info, { key: "Escape" });
      await waitFor(() => expect(modelPanel()).toBeNull());
      expect(onSave).not.toHaveBeenCalled();
    });

    it("shows another model's details in their place, and closes on a second press", async () => {
      renderPicker();
      const panel = await openPanel();
      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell B" }));
      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell A" }));
      expect(within(panel).queryByRole("group", { name: "Om Modell B" })).toBeNull();
      const details = within(panel).getByRole("group", { name: "Om Modell A" });
      await waitFor(() => expect(document.activeElement).toBe(details));

      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell A" }));
      expect(within(panel).queryByRole("group", { name: "Om Modell A" })).toBeNull();
    });

    it("says what the model is for, where it runs, what it can do and what it costs", async () => {
      renderPicker();
      const panel = await openPanel();
      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell B" }));
      const details = within(panel).getByRole("group", { name: "Om Modell B" });
      const fact = (term: string) =>
        within(details).getByText(term, { selector: "dt" }).nextElementSibling?.textContent;

      expect(within(details).getByText("För långa dokument och avtal.")).toBeTruthy();
      expect(within(details).getByText("Leverantör B")).toBeTruthy();
      // The maker's logo heads the details as it heads the row; the vendor is named in text.
      const logo = within(details).getByText("Modell B").parentElement?.previousElementSibling;
      expect(logo?.getAttribute("aria-hidden")).toBe("true");
      expect(fact("Driftas i")).toBe("Sverige");
      expect(fact("Kontext")).toBe("128K tokens");
      expect(fact("Kan")).toBe("Läsa bilder och använda verktyg");
      expect(fact("Kan inte")).toBe("Resonera");
      expect(fact("Pris")).toBe("$2.00 in och $6.00 ut per miljon tokens");
    });

    it("leaves out the prices where the organisation hides them, and says when a description is missing", async () => {
      renderPicker({ showPricing: false });
      const panel = await openPanel();
      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell B" }));
      expect(within(panel).queryByText("Pris")).toBeNull();

      fireEvent.click(within(panel).getByRole("button", { name: "Mer om Modell A" }));
      const details = within(panel).getByRole("group", { name: "Om Modell A" });
      expect(within(details).getByText("Modellen saknar beskrivning.")).toBeTruthy();
      // Nothing is known about where it runs: the row is left out.
      expect(within(details).queryByText("Driftas i")).toBeNull();
    });
  });

  describe("the level menu", () => {
    it("offers the model's levels and saves a chosen one as it closes", async () => {
      const { onSave } = renderPicker();
      const panel = await openLevels();
      const levels = within(panel).getByRole("radiogroup", { name: "Resonemangsnivå" });
      expect(
        within(levels)
          .getAllByRole("radio")
          .map((radio) => radio.getAttribute("value"))
      ).toEqual(["default", "low", "medium", "high"]);
      // Following the organisation: its default, with the level it is now, is chosen.
      expect(
        within(levels).getByRole("radio", {
          name: "Standard Organisationens nivå, nu Medel",
          checked: true
        })
      ).toBeTruthy();
      await expectNoAxeViolations(panel);

      fireEvent.click(within(levels).getByRole("radio", { name: "Hög" }));
      expect(onSave.mock.calls).toEqual([[{ level: "high" }]]);
      expect(levelPill().getAttribute("aria-label")).toBe("Resonemangsnivå: Hög");
      await waitFor(() => expect(levelPanel()).toBeNull());
    });

    it("saves null for the organisation's default level", async () => {
      const { onSave } = renderPicker({ storedLevel: "high" });
      const panel = await openLevels();
      fireEvent.click(within(panel).getByRole("radio", { name: /^Standard/ }));
      expect(onSave.mock.calls).toEqual([[{ level: null }]]);
    });

    it("tells an own level that equals the default apart, and lets it go back to following the default", async () => {
      const onSave = vi.fn(() => Promise.resolve());
      const assistantId = anotherAssistant();
      const picker = (storedLevel: string | null, policyDefaultLevel: string) => (
        <ModelReasoningPicker
          assistantId={assistantId}
          models={MODELS}
          selectedId="model-a"
          storedLevel={storedLevel}
          policyDefaultLevel={policyDefaultLevel}
          onSave={onSave}
        />
      );
      const view = renderInApp(picker("medium", "medium"));
      // The account has a level of its own, the same as the organisation's.
      expect(levelPill().getAttribute("aria-label")).toBe("Resonemangsnivå: Medel");
      const panel = await openLevels();
      expect(within(panel).getByRole("radio", { name: "Medel", checked: true })).toBeTruthy();
      fireEvent.click(within(panel).getByRole("radio", { name: /^Standard/, checked: false }));
      await waitFor(() => expect(onSave).toHaveBeenCalledWith({ level: null }));

      // Saved as no level of its own, it follows when the organisation changes its default.
      view.rerender(picker(null, "high"));
      await waitFor(() =>
        expect(levelPill().getAttribute("aria-label")).toBe("Resonemangsnivå: Standard")
      );
      expect(
        within(await openLevels()).getByRole("radio", {
          name: "Standard Organisationens nivå, nu Hög",
          checked: true
        })
      ).toBeTruthy();
    });

    it("offers the model's own behaviour as the default when the organisation sets none", async () => {
      const { onSave } = renderPicker({ policyDefaultLevel: null, storedLevel: "low" });
      const panel = await openLevels();
      expect(within(panel).getAllByRole("radio")).toHaveLength(4);
      fireEvent.click(within(panel).getByRole("radio", { name: "Standard Modellens egen nivå" }));
      expect(onSave.mock.calls).toEqual([[{ level: null }]]);
    });
  });

  describe("a pinned model", () => {
    it("shows its details in place of a list, and still lets the level be chosen", async () => {
      renderPicker({ locked: MODELS[1], selectedId: "model-b" });
      const panel = await openPanel("Chattmodell: Modell B");
      expect(within(panel).queryByRole("radiogroup")).toBeNull();
      expect(within(panel).getByText("Låst av administratör")).toBeTruthy();
      expect(within(panel).getByText("För långa dokument och avtal.")).toBeTruthy();
      await expectNoAxeViolations(panel);
      cleanup();

      // The level is saved alone: a pinned model is never sent.
      const pinned = renderPicker({ locked: MODELS[0] });
      fireEvent.click(within(await openLevels()).getByRole("radio", { name: "Låg" }));
      expect(pinned.onSave.mock.calls).toEqual([[{ level: "low" }]]);
      await waitFor(() => expect(levelPanel()).toBeNull());
    });
  });

  describe("on a phone", () => {
    beforeEach(() => setViewport("phone"));

    it("opens one sheet with the levels under the list, and stays open as choices are made", async () => {
      const { onSave } = renderPicker();
      const sheet = await openPanel();
      expect(sheet.tagName).toBe("DIALOG");
      const levels = within(sheet).getByRole("radiogroup", { name: "Resonemangsnivå" });
      expect(within(levels).getByRole("radio", { name: "Standard", checked: true })).toBeTruthy();
      expect(within(sheet).getByText("Standard är Medel")).toBeTruthy();
      await expectNoAxeViolations(sheet);

      // No pill shows the gauge here: it heads the levels, and answers each choice.
      const needle = sheet.querySelector<SVGElement>("[data-needle]")!;
      expect(needle.style.transform).toBe("rotate(0deg)");
      fireEvent.click(within(levels).getByRole("radio", { name: "Hög" }));
      expect(needle.style.transform).toBe("rotate(45deg)");
      // Shown at once, saved once the choice has rested.
      expect(
        screen.getByRole("button", { name: "Chattmodell: Modell A, Hög resonemangsnivå" })
      ).toBeTruthy();
      await waitFor(() => expect(onSave).toHaveBeenCalledWith({ level: "high" }));
      expect(modelPanel()).not.toBeNull();

      fireEvent.click(within(sheet).getByRole("button", { name: "Stäng" }));
      await waitFor(() => expect(modelPanel()).toBeNull());
    });

    it("saves the model the choice rests on at once when the sheet closes", async () => {
      const { onSave } = renderPicker();
      const sheet = await openPanel();
      fireEvent.click(within(sheet).getByRole("radio", { name: "Modell B" }));
      expect(onSave).not.toHaveBeenCalled();
      expect(modelPanel()).not.toBeNull();

      fireEvent.click(within(sheet).getByRole("button", { name: "Stäng" }));
      expect(onSave.mock.calls).toEqual([[{ modelId: "model-b" }]]);
    });

    it("opens a model's details in a sheet of their own over the list, without choosing the model", async () => {
      const { onSave } = renderPicker();
      const sheet = await openPanel();
      const info = within(sheet).getByRole("button", { name: "Mer om Modell B" });
      expect(info.getAttribute("aria-haspopup")).toBe("dialog");
      expect(info.getAttribute("aria-expanded")).toBe("false");
      info.focus();
      fireEvent.click(info);

      const details = await screen.findByRole("dialog", { name: "Om Modell B" });
      expect(details.tagName).toBe("DIALOG");
      expect(details).not.toBe(sheet);
      expect(info.getAttribute("aria-expanded")).toBe("true");
      expect(
        details.querySelector(`#${CSS.escape(info.getAttribute("aria-controls")!)}`)
      ).not.toBeNull();
      // The vendor heads the details: no heading above them names it here.
      expect(within(details).getByText("Leverantör B")).toBeTruthy();
      // The list is as it was beneath them, and nothing is chosen.
      expect(modelPanel()).not.toBeNull();
      expect(
        within(sheet).getByRole("radio", { name: "Modell A", checked: true, hidden: true })
      ).toBeTruthy();
      await expectNoAxeViolations(details);

      fireEvent.click(within(details).getByRole("button", { name: "Stäng" }));
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "Om Modell B" })).toBeNull());
      expect(info.getAttribute("aria-expanded")).toBe("false");
      // Back in the list, on the button that opened them.
      await waitFor(() => expect(document.activeElement).toBe(info));
      expect(modelPanel()).not.toBeNull();
      expect(onSave).not.toHaveBeenCalled();
    });

    it("closes the details with the list's sheet, and opens another model's afterwards", async () => {
      renderPicker();
      const sheet = await openPanel();
      fireEvent.click(within(sheet).getByRole("button", { name: "Mer om Modell B" }));
      await screen.findByRole("dialog", { name: "Om Modell B" });

      // The list's own close button: the first in the page, the details' follows it.
      fireEvent.click(within(sheet).getAllByRole("button", { name: "Stäng", hidden: true })[0]!);
      await waitFor(() => expect(modelPanel()).toBeNull());
      expect(screen.queryByRole("dialog", { name: "Om Modell B" })).toBeNull();

      const again = await openPanel();
      expect(screen.queryByRole("dialog", { name: "Om Modell B" })).toBeNull();
      fireEvent.click(within(again).getByRole("button", { name: "Mer om Modell A" }));
      expect(await screen.findByRole("dialog", { name: "Om Modell A" })).toBeTruthy();
    });

    it("brings the chosen model into view each time the sheet opens", async () => {
      const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
      try {
        const more = Array.from({ length: 8 }, (_, index) =>
          model({ id: `extra-${index}`, name: `extra-${index}`, org: "Annan" })
        );
        renderPicker({ models: [...more, ...MODELS], selectedId: "model-b" });
        // The sheet keeps its content while closed: what ran at mount, on a hidden list, does not count.
        await act(() => new Promise((done) => requestAnimationFrame(done)));
        // The row, not its button: a name that wraps comes into view with it.
        const broughtIntoView = () => {
          const chosen = screen
            .getByRole("radio", { name: /Modell B/, checked: true, hidden: true })
            .closest("[data-model-row]");
          return chosen !== null && scrolled.mock.contexts.includes(chosen);
        };
        for (const time of ["first", "again"]) {
          scrolled.mockClear();
          const sheet = await openPanel();
          await waitFor(() => expect(broughtIntoView(), time).toBe(true));
          fireEvent.click(within(sheet).getByRole("button", { name: "Stäng" }));
          await waitFor(() => expect(modelPanel()).toBeNull());
        }
      } finally {
        scrolled.mockRestore();
      }
    });
  });

  describe("a model and a level chosen together", () => {
    // A phone's sheet holds the models and the levels and stays open between choices.
    beforeEach(() => setViewport("phone"));

    /** A model without levels, the one in use; one with levels; another without. */
    const RACE_MODELS = [
      model({ id: "plain", name: "plain", nickname: "Enkel" }),
      MODELS[0]!,
      model({ id: "delta", name: "delta", nickname: "Delta" })
    ];

    function deferred() {
      let resolve!: () => void;
      let reject!: (error: Error) => void;
      const promise = new Promise<void>((done, fail) => {
        resolve = done;
        reject = fail;
      });
      return { promise, resolve, reject };
    }

    async function choose(panel: HTMLElement, name: string | RegExp) {
      fireEvent.click(within(panel).getByRole("radio", { name }));
    }

    afterEach(() => vi.useRealTimers());

    it("saves one model without a level when the level was for a model passed over", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const { onSave } = renderPicker({ models: RACE_MODELS, selectedId: "plain" });
      const panel = await openPanel("Chattmodell: Enkel");
      await choose(panel, /Modell A/);
      await choose(panel, "Låg");
      await choose(panel, /Delta/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ modelId: "delta" }]]);
    });

    it("saves a model and its level in one update", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const { onSave } = renderPicker({ models: RACE_MODELS, selectedId: "plain" });
      const panel = await openPanel("Chattmodell: Enkel");
      await choose(panel, /Modell A/);
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ modelId: "model-a", level: "high" }]]);
    });

    it.each(["lands", "is refused"])(
      "shows the last choice until its own save is done when an earlier save %s",
      async (outcome) => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        const saves = [deferred(), deferred()];
        const onSave = vi.fn(() => saves[onSave.mock.calls.length - 1]!.promise);
        const assistantId = anotherAssistant();
        const picker = (selectedId: string) => (
          <ModelReasoningPicker
            assistantId={assistantId}
            models={RACE_MODELS}
            selectedId={selectedId}
            storedLevel={null}
            policyDefaultLevel="medium"
            onSave={onSave}
          />
        );
        const { rerender } = renderInApp(picker("plain"));
        const panel = await openPanel("Chattmodell: Enkel");
        const pill = () => screen.getByRole("button", { name: /^Chattmodell: / });

        await choose(panel, /Delta/);
        await act(() => vi.advanceTimersByTimeAsync(300));
        await choose(panel, /Enkel/);
        await act(() => vi.advanceTimersByTimeAsync(300));
        expect(onSave.mock.calls).toEqual([[{ modelId: "delta" }], [{ modelId: "plain" }]]);

        await act(async () => {
          if (outcome === "lands") saves[0]!.resolve();
          else saves[0]!.reject(new Error("refused"));
          await saves[0]!.promise.catch(() => {});
        });
        // A save that lands refetches the chat: its model is then the one stored.
        if (outcome === "lands") rerender(picker("delta"));
        // The older save is done: the newer choice is still shown, still saving.
        expect(pill().getAttribute("aria-label")).toBe("Chattmodell: Enkel");
        expect(pill().getAttribute("aria-busy")).toBe("true");

        await act(async () => {
          saves[1]!.resolve();
          await saves[1]!.promise;
        });
        rerender(picker("plain"));
        expect(pill().getAttribute("aria-label")).toBe("Chattmodell: Enkel");
        expect(pill().getAttribute("aria-busy")).toBeNull();
      }
    );

    it("shows the stored choice again when the latest save is refused", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const refused = deferred();
      const { onSave } = renderPicker({ models: RACE_MODELS, selectedId: "plain" });
      onSave.mockImplementation(() => refused.promise);
      const panel = await openPanel("Chattmodell: Enkel");
      const pill = () => screen.getByRole("button", { name: /^Chattmodell: / });
      await choose(panel, /Delta/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(pill().getAttribute("aria-label")).toBe("Chattmodell: Delta");
      await act(async () => {
        refused.reject(new Error("refused"));
        await refused.promise.catch(() => {});
      });
      expect(pill().getAttribute("aria-label")).toBe("Chattmodell: Enkel");
      expect(pill().getAttribute("aria-busy")).toBeNull();
    });

    /** Two models with levels, the first in use on Låg. */
    const LEVEL_MODELS = [
      MODELS[0]!,
      model({
        id: "model-c",
        name: "model-c",
        nickname: "Modell C",
        reasoning: true,
        supported_model_kwargs: MODELS[0]!.supported_model_kwargs
      })
    ];

    it("sends a level chosen while the model's save is open together with that model", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const saves = [deferred(), deferred()];
      const onSave = vi.fn(() => saves[onSave.mock.calls.length - 1]!.promise);
      renderPicker({ models: LEVEL_MODELS, storedLevel: "low", onSave });
      const panel = await openPanel();
      await choose(panel, /Modell C/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      // Were the model's save refused, the level is still checked against Modell C, not stored on Modell A.
      expect(onSave.mock.calls).toEqual([
        [{ modelId: "model-c" }],
        [{ modelId: "model-c", level: "high" }]
      ]);
      await act(async () => {
        saves[0]!.reject(new Error("refused"));
        saves[1]!.resolve();
        await saves[1]!.promise;
      });
    });

    it("sends the level with the model chosen last while two model saves are open", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const onSave = vi.fn(() => new Promise<void>(() => {}));
      renderPicker({ models: LEVEL_MODELS, storedLevel: "low", onSave });
      const panel = await openPanel();
      await choose(panel, /Modell C/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, /Modell A/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls.at(-1)).toEqual([{ modelId: "model-a", level: "high" }]);
    });

    it("never sends a pinned model, also with a level's save open", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const onSave = vi.fn(() => new Promise<void>(() => {}));
      renderPicker({ models: LEVEL_MODELS, locked: MODELS[0], storedLevel: "low", onSave });
      const panel = await openPanel();
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, "Medel");
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ level: "high" }], [{ level: "medium" }]]);
    });

    it("sends nothing for a rest that ends where it began, also with a model's save open", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const onSave = vi.fn(() => new Promise<void>(() => {}));
      renderPicker({ models: LEVEL_MODELS, storedLevel: "low", onSave });
      const panel = await openPanel();
      await choose(panel, /Modell C/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, "Hög");
      await choose(panel, "Låg");
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ modelId: "model-c" }]]);
    });

    it("with no save open, a rest sends only what it changed", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const { onSave } = renderPicker({ models: LEVEL_MODELS, storedLevel: "low" });
      const panel = await openPanel();
      // There and back within one rest: nothing.
      await choose(panel, /Modell C/);
      await choose(panel, /Modell A/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave).not.toHaveBeenCalled();
      // A level alone, then a model once that save has settled: each its own part.
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, /Modell C/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ level: "high" }], [{ modelId: "model-c" }]]);
    });

    it("carries a level whose save is open into a later model's save", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const saves = [deferred(), deferred(), deferred()];
      const onSave = vi.fn(() => saves[onSave.mock.calls.length - 1]!.promise);
      renderPicker({ models: LEVEL_MODELS, storedLevel: "low", onSave });
      const panel = await openPanel();
      await choose(panel, /Modell C/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      await act(async () => {
        saves[0]!.resolve();
        await saves[0]!.promise;
      });
      await choose(panel, /Modell A/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls.at(-1)).toEqual([{ modelId: "model-a", level: "high" }]);
    });

    it("carries only what a save sent, not a model chosen and let go within a rest", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const onSave = vi.fn(() => new Promise<void>(() => {}));
      renderPicker({ models: LEVEL_MODELS, storedLevel: "low", onSave });
      const panel = await openPanel();
      await choose(panel, "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      // There and back within one rest, with the level's save open: nothing saved, nothing carried.
      await choose(panel, /Modell C/);
      await choose(panel, /Modell A/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      await choose(panel, "Medel");
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ level: "high" }], [{ level: "medium" }]]);
    });

    it("keeps a choice still saving to its own assistant", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      renderPicker({
        models: LEVEL_MODELS,
        storedLevel: "low",
        onSave: vi.fn(() => new Promise<void>(() => {}))
      });
      await choose(await openPanel(), /Modell C/);
      await act(() => vi.advanceTimersByTimeAsync(300));
      cleanup();

      // Another assistant's picker, while that save is still on its way.
      const { onSave } = renderPicker({ models: LEVEL_MODELS, storedLevel: "low" });
      const pill = screen.getByRole("button", { name: /^Chattmodell: / });
      expect(pill.getAttribute("aria-label")).toBe("Chattmodell: Modell A, Låg resonemangsnivå");
      expect(pill.getAttribute("aria-busy")).toBeNull();
      await choose(await openPanel(), "Hög");
      await act(() => vi.advanceTimersByTimeAsync(300));
      expect(onSave.mock.calls).toEqual([[{ level: "high" }]]);
    });
  });
});
