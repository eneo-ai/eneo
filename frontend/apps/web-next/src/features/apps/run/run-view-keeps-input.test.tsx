// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { flushAnnouncements, recordAnnouncements, renderInApp } from "@/test/render";
import type { App } from "../apps";
import { RunView } from "./run-view";

const api = vi.hoisted(() => ({ POST: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/jobs/use-jobs", () => ({ useJobs: () => ({ trackJob: vi.fn() }) }));
const saveBlob = vi.hoisted(() => vi.fn());
vi.mock("@/features/files/signed-file-url", () => ({ saveBlob }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function app(type: App["input_fields"][number]["type"]): App {
  return {
    id: "app-1",
    name: "Protokoll",
    description: null,
    input_fields: [
      {
        type,
        limit: { max_files: 1, max_size: 1_000_000 },
        accepted_file_types: [
          { mimetype: "audio/webm", size_limit: 1_000_000, extensions: ["webm"] }
        ]
      }
    ],
    completion_model: { id: "model-1", name: "gpt-5" },
    transcription_model: { id: "model-2", name: "whisper", usable_in_space: true }
  } as unknown as App;
}

/** jsdom has no microphone. This one hears what a test says into it. */
function fakeMicrophone() {
  const released = vi.fn();
  let hear: (data: Blob) => void;
  class Recorder extends EventTarget {
    static isTypeSupported = () => false;
    state = "inactive";
    mimeType = "audio/webm";
    start() {
      this.state = "recording";
      hear = (data) => this.dispatchEvent(Object.assign(new Event("dataavailable"), { data }));
    }
    stop() {
      this.state = "inactive";
      queueMicrotask(() => this.dispatchEvent(new Event("stop")));
    }
  }
  const track = Object.assign(new EventTarget(), { stop: released });
  const tracks = () => [track];
  const stream = Object.assign(new EventTarget(), { getTracks: tracks, getAudioTracks: tracks });
  vi.stubGlobal("MediaRecorder", Recorder);
  vi.stubGlobal(
    "AudioContext",
    class {
      close = async () => {};
      createAnalyser = () => ({ fftSize: 8, getFloatTimeDomainData: () => {} });
      createMediaStreamSource = () => ({ connect: () => {} });
    }
  );
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: async () => stream } });
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:recording");
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue();
  return { released, hear: (sound: string) => act(() => hear(new Blob([sound]))) };
}

describe.each([
  [
    "transcription model",
    { transcription_model: null },
    "Appen tar emot ljud men har ingen transkriptionsmodell som får användas i denna yta. Den som kan redigera appen behöver välja en. Om det inte finns någon att välja behöver en administratör aktivera en för ytan."
  ],
  [
    "AI model",
    { completion_model: null },
    "Ingen AI-modell tillgänglig. Kontakta din administratör för att aktivera modeller."
  ]
] as const)("when a recorder app loses its %s while its page is open", (_, loss, reason) => {
  const recorderApp = app("audio-recorder");
  const page = (changes: Partial<App> = {}) => (
    <RunView app={{ ...recorderApp, ...changes }} resultHref={(id) => `/runs/${id}`} />
  );
  const kept = "Din inspelning finns kvar. Du kan spara den som en fil.";

  it("lets a recording under way finish, and gives it back", async () => {
    const microphone = fakeMicrophone();
    const { container, rerender } = renderInApp(page());
    fireEvent.click(screen.getByRole("button", { name: "Starta inspelning" }));
    const stop = await screen.findByRole("button", { name: "Stoppa inspelning" });
    microphone.hear("before");

    const said = recordAnnouncements();
    rerender(page(loss));
    expect(microphone.released).not.toHaveBeenCalled();
    expect(within(container).getByText(reason)).toBeTruthy();
    expect(within(container).getByText(kept)).toBeTruthy();
    await flushAnnouncements();
    expect(said).toEqual([`${kept} ${reason}`]);
    await expectNoAxeViolations(container);

    microphone.hear("after");
    fireEvent.click(stop);
    fireEvent.click(await screen.findByRole("button", { name: "Spara som fil" }));
    expect((saveBlob.mock.calls[0]![0] as File).size).toBe("beforeafter".length);

    // It is not sent until the app can be run again.
    expect(screen.queryByRole("button", { name: "Använd denna inspelning" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Kör appen" })).toBeNull();
    rerender(page());
    expect(within(container).queryByText(reason)).toBeNull();
    expect(within(container).queryByText(kept)).toBeNull();
    expect(screen.getByRole("button", { name: "Använd denna inspelning" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Kör appen" })).toBeTruthy();
    expect(api.POST).not.toHaveBeenCalled();
  });

  it("asks for nothing new", async () => {
    const microphone = fakeMicrophone();
    const { container, rerender } = renderInApp(page());
    fireEvent.click(screen.getByRole("button", { name: "Starta inspelning" }));
    const stop = await screen.findByRole("button", { name: "Stoppa inspelning" });
    microphone.hear("a meeting");
    fireEvent.click(stop);
    await screen.findByRole("button", { name: "Kassera" });

    rerender(page(loss));
    fireEvent.click(screen.getByRole("button", { name: "Kassera" }));
    fireEvent.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Kassera" })
    );
    expect(within(container).getByText(reason)).toBeTruthy();
    expect(within(container).queryByText(kept)).toBeNull();
    expect(within(container).queryAllByRole("button")).toHaveLength(0);
  });

  it("says so when the recording that ends had no sound", async () => {
    fakeMicrophone();
    const { container, rerender } = renderInApp(page());
    fireEvent.click(screen.getByRole("button", { name: "Starta inspelning" }));
    const stop = await screen.findByRole("button", { name: "Stoppa inspelning" });
    rerender(page(loss));
    fireEvent.click(stop);
    expect(await within(container).findByText("Ingen ljuddata spelades in")).toBeTruthy();
    expect(within(container).queryAllByRole("button")).toHaveLength(0);
  });
});

it("keeps a typed text while the app has no AI model, but asks for none", () => {
  const textApp = app("text-field");
  const page = (completion_model: App["completion_model"]) => (
    <RunView app={{ ...textApp, completion_model }} resultHref={(id) => `/runs/${id}`} />
  );
  const { rerender } = renderInApp(page(textApp.completion_model));
  const field = screen.getByRole<HTMLTextAreaElement>("textbox");
  fireEvent.change(field, { target: { value: "Beslut och ansvariga" } });

  rerender(page(null));
  expect(field.isConnected).toBe(true);
  expect(field.value).toBe("Beslut och ansvariga");
  expect(field.readOnly).toBe(true);
  expect(screen.queryByRole("button", { name: "Kör appen" })).toBeNull();

  rerender(page(textApp.completion_model));
  expect(field.readOnly).toBe(false);
  expect(screen.getByRole("button", { name: "Kör appen" })).toBeTruthy();

  fireEvent.change(field, { target: { value: "" } });
  rerender(page(null));
  expect(screen.queryByRole("textbox")).toBeNull();
});
