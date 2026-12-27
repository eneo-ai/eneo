// @vitest-environment jsdom
import { ResourceEditor, EditorSaveBar } from "@/features/spaces/resource-editor";
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp } from "@/test/render";
import type { App } from "../apps";

const update = vi.hoisted(() => vi.fn().mockResolvedValue({}));
const transcription = vi.hoisted(() => ({ models: [] as { id: string; name: string }[] }));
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
  const audioApp = {
    ...app,
    input_fields: [{ type: "audio-upload", description: null }],
    transcription_model: { id: "whisper" }
  } as unknown as App;

  function renderSection(edited: App) {
    return renderInApp(
      <ResourceEditor save={update}>
        <AiSection app={edited} />
        <EditorSaveBar />
      </ResourceEditor>
    );
  }

  it("says what an administrator needs to do when the space has none", async () => {
    const { container } = renderSection(audioApp);

    const row = screen.getByRole("group", { name: "Transkriptionsmodell" });
    expect(row.textContent).toContain(
      "En administratör behöver aktivera en transkriptionsmodell i ytans inställningar"
    );
    expect(screen.queryByRole("combobox", { name: "Transkriptionsmodell" })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("shows no model as chosen when the app's model has left the space, and saves another", async () => {
    transcription.models = [{ id: "whisper-2", name: "Whisper 2" }];
    renderSection(audioApp);

    const select = screen.getByRole("combobox", { name: "Transkriptionsmodell" });
    expect(select.textContent).toBe("Välj en modell...");
    // Nothing to save until the user has chosen.
    expect(screen.queryByRole("button", { name: "Spara" })).toBeNull();

    fireEvent.keyDown(select, { key: "Enter" });
    fireEvent.click(await screen.findByRole("option", { name: "Whisper 2" }));
    fireEvent.click(screen.getByRole("button", { name: "Spara" }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith({ transcription_model: { id: "whisper-2" } })
    );
  });

  it("asks for none when the app takes no audio", () => {
    renderSection(app);

    expect(screen.queryByText("Transkriptionsmodell")).toBeNull();
  });
});
