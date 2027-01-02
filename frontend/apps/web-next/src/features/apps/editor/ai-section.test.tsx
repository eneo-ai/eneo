// @vitest-environment jsdom
import { ResourceEditor, EditorSaveBar, useEditorField } from "@/features/spaces/resource-editor";
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { App } from "../apps";

const update = vi.hoisted(() => vi.fn().mockResolvedValue({}));
const transcription = vi.hoisted(() => ({
  models: [] as {
    id: string;
    name: string;
    usable_in_space: boolean;
    migrated_to_model_id?: string;
  }[]
}));
vi.mock("@/features/spaces/use-space", () => ({
  useSpace: () => ({
    routeId: "space-1",
    space: {
      transcription_models: transcription.models,
      completion_models: [
        {
          id: "gpt-4o",
          name: "gpt-4o",
          nickname: "GPT-4o",
          org: "OpenAI",
          max_input_tokens: 128_000,
          supported_model_kwargs: { temperature: { supported: true, minimum: 0, maximum: 2 } }
        }
      ]
    }
  })
}));

import { AiSection } from "./ai-section";

// Radix Select scrolls its selected option into view; jsdom has no layout.
beforeAll(() => {
  Element.prototype.scrollIntoView = () => {};
});
afterEach(() => {
  cleanup();
  update.mockClear();
  transcription.models = [];
});

const app = {
  id: "app-1",
  input_fields: [{ type: "text-field", description: null }],
  completion_model: { id: "gpt-4o" },
  completion_model_kwargs: {},
  transcription_model: null
} as unknown as App;

async function chooseBehaviour(name: string) {
  fireEvent.keyDown(await screen.findByRole("combobox", { name: "Modellbeteende" }), {
    key: "Enter"
  });
  fireEvent.click(await screen.findByRole("option", { name }));
}

const savedKwargs = () =>
  update.mock.calls.map(
    ([body]) => (body as { completion_model_kwargs: unknown }).completion_model_kwargs
  );

describe("the app editor's model behaviour", () => {
  it("saves a preset only after confirmation", async () => {
    renderInApp(
      <ResourceEditor save={update}>
        <AiSection app={app} />
        <EditorSaveBar />
      </ResourceEditor>
    );
    await chooseBehaviour("Kreativ");
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await waitFor(() => expect(savedKwargs()).toEqual([{ temperature: 1.25 }]));
  });

  it("saves a typed custom temperature once, on Save", async () => {
    renderInApp(
      <ResourceEditor save={update}>
        <AiSection app={app} />
        <EditorSaveBar />
      </ResourceEditor>
    );
    await chooseBehaviour("Anpassad");
    expect(update).not.toHaveBeenCalled();
    const temperature = screen.getByLabelText("Temperatur");
    fireEvent.change(temperature, { target: { value: "9" } });
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    expect(update).not.toHaveBeenCalled();
    expect(temperature.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(temperature, { target: { value: "0.7" } });
    fireEvent.change(temperature, { target: { value: "0.75" } });
    expect(update).not.toHaveBeenCalled();

    fireEvent.blur(temperature);
    expect(update).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await waitFor(() => expect(savedKwargs()).toEqual([{ temperature: 0.75 }]));
  });
});

describe("the app editor's transcription model", () => {
  // Switched off, or no longer classified for the space, but still in both.
  const lost = { id: "whisper", name: "Whisper", usable_in_space: false };
  const usable = { id: "whisper-2", name: "Whisper 2", usable_in_space: true };
  const audioApp = {
    ...app,
    input_fields: [{ type: "audio-upload", description: null }],
    transcription_model: lost
  } as unknown as App;

  function TakeAudio() {
    const input = useEditorField({
      key: "input",
      value: "text-field" as "text-field" | "audio-upload",
      patch: (type) => ({ input_fields: [{ type, description: null }] })
    });
    return <button onClick={() => input.setValue("audio-upload")}>Ta emot ljud</button>;
  }

  function renderSection(edited: App) {
    return renderInApp(
      <ResourceEditor save={update}>
        <TakeAudio />
        <AiSection app={edited} />
        <EditorSaveBar />
      </ResourceEditor>
    );
  }

  const modelSelect = () => screen.getByRole("combobox", { name: "Transkriptionsmodell" });
  const description = (element: HTMLElement) =>
    document.getElementById(element.getAttribute("aria-describedby") ?? "")?.textContent;

  it.each([
    ["none", []],
    ["none it may use", [lost]]
  ])("says that an administrator needs to enable one when the space has %s", async (_, models) => {
    transcription.models = models;
    const { container } = renderSection(audioApp);

    const row = screen.getByRole("group", { name: "Transkriptionsmodell" });
    expect(row.textContent).toContain(
      "Ytan har ingen transkriptionsmodell som får användas. En administratör behöver aktivera en"
    );
    expect(screen.queryByRole("combobox", { name: "Transkriptionsmodell" })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("keeps a migrated model visible on the app that already uses it", () => {
    transcription.models = [
      { ...lost, usable_in_space: true, migrated_to_model_id: usable.id },
      usable
    ];
    renderSection(audioApp);
    expect(modelSelect().textContent).toBe("Whisper");
    expect(screen.queryByRole("button", { name: "Spara" })).toBeNull();
  });

  it("offers only usable, unmigrated replacements and saves the choice", async () => {
    const retired = { ...usable, id: "old", name: "Old", migrated_to_model_id: usable.id };
    transcription.models = [lost, retired, usable];
    const { container } = renderSection(audioApp);

    expect(modelSelect().textContent).toBe("Välj en modell...");
    expect(description(modelSelect())).toContain(
      "Appen har ingen transkriptionsmodell som får användas i denna yta. Välj en"
    );
    // Nothing to save until the user has chosen.
    expect(screen.queryByRole("button", { name: "Spara" })).toBeNull();
    await expectNoAxeViolations(container);

    fireEvent.keyDown(modelSelect(), { key: "Enter" });
    const options = await screen.findAllByRole("option");
    expect(options.map((option) => option.textContent)).toEqual(["Whisper 2"]);
    fireEvent.click(options[0]!);
    expect(description(modelSelect())).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith({ transcription_model: { id: "whisper-2" } })
    );
  });

  it.each([
    ["has none, as saving gives it one", null, false],
    ["has one it may no longer use", lost, true]
  ])("when the app starts to take audio and %s", (_, saved, asks) => {
    transcription.models = [lost, usable];
    renderSection({ ...app, transcription_model: saved } as unknown as App);

    fireEvent.click(screen.getByRole("button", { name: "Ta emot ljud" }));

    expect(modelSelect().textContent).toBe("Välj en modell...");
    expect(description(modelSelect()) !== undefined).toBe(asks);
  });

  it("asks for none when the app takes no audio", () => {
    renderSection(app);

    expect(screen.queryByText("Transkriptionsmodell")).toBeNull();
  });
});
