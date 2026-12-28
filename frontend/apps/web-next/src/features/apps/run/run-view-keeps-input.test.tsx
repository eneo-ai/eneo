// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoAxeViolations } from "@/test/axe";
import { flushAnnouncements, recordAnnouncements, renderInApp } from "@/test/render";
import type { App } from "../apps";
import { RunView } from "./run-view";

const api = vi.hoisted(() => ({ POST: vi.fn(), DELETE: vi.fn() }));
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

type FieldType = App["input_fields"][number]["type"];

function app(type: FieldType): App {
  return {
    id: "app-1",
    name: "Protokoll",
    description: null,
    input_fields: [
      {
        type,
        description: "Spela in mötet",
        limit: { max_files: 2, max_size: 1_000_000 },
        accepted_file_types: [
          { mimetype: "audio/webm", size_limit: 1_000_000, extensions: ["webm"] }
        ]
      }
    ],
    completion_model: { id: "model-1", name: "gpt-5" },
    transcription_model: { id: "model-2", name: "whisper", usable_in_space: true }
  } as unknown as App;
}

/** jsdom has no microphone. This one hears what a test says into it, once it is `allowed`. */
function fakeMicrophone(allowed = Promise.resolve()) {
  const started = vi.fn();
  const released = vi.fn();
  let hear: (data: Blob) => void;
  class Recorder extends EventTarget {
    static isTypeSupported = () => false;
    state = "inactive";
    mimeType = "audio/webm";
    start() {
      started();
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
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: () => allowed.then(() => stream) } });
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:recording");
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue();
  return { started, released, hear: (sound: string) => act(() => hear(new Blob([sound]))) };
}

/** The server keeps an uploaded file until it is told to delete it. */
function fakeStorage() {
  api.POST.mockResolvedValue({ data: { id: "file-1" }, response: new Response("{}") });
  api.DELETE.mockResolvedValue({ response: new Response(null, { status: 204 }) });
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
] as const)("when an audio app loses its %s while its page is open", (_, loss, reason) => {
  const page = (changes: Partial<App> = {}, type: FieldType = "audio-recorder") => (
    <RunView app={{ ...app(type), ...changes }} resultHref={(id) => `/runs/${id}`} />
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

  it("starts no recording when the microphone is allowed afterwards", async () => {
    const question = Promise.withResolvers<void>();
    const microphone = fakeMicrophone(question.promise);
    const { container, rerender } = renderInApp(page());
    fireEvent.click(screen.getByRole("button", { name: "Starta inspelning" }));

    const said = recordAnnouncements();
    rerender(page(loss));
    await flushAnnouncements();
    expect(said).toEqual([reason]);
    expect(within(container).queryByText(kept)).toBeNull();
    question.resolve();
    await waitFor(() => expect(microphone.released).toHaveBeenCalledOnce());
    expect(microphone.started).not.toHaveBeenCalled();
    expect(within(container).queryAllByRole("button")).toHaveLength(0);

    rerender(page());
    const start = screen.getByRole("button", { name: "Starta inspelning" });
    expect(start.getAttribute("aria-busy")).not.toBe("true");
    fireEvent.click(start);
    await screen.findByRole("button", { name: "Stoppa inspelning" });
    expect(microphone.started).toHaveBeenCalledOnce();
  });

  it("keeps an uploaded file until it is removed, but takes no other", async () => {
    fakeStorage();
    const { container, rerender } = renderInApp(page({}, "audio-upload"));
    const picker = container.querySelector<HTMLInputElement>('input[type="file"]')!;
    const choose = (name: string) =>
      fireEvent.change(picker, {
        target: { files: [new File(["sound"], name, { type: "audio/webm" })] }
      });
    choose("möte.webm");
    const remove = await screen.findByRole("button", { name: "Ta bort bilaga" });
    remove.focus();

    rerender(page(loss, "audio-upload"));
    expect(within(container).getByText(reason)).toBeTruthy();
    expect(within(container).getByText("möte.webm")).toBeTruthy();
    expect(within(container).getAllByRole("button")).toEqual([remove]);
    expect(document.activeElement).toBe(remove);
    await expectNoAxeViolations(container);
    // The system's file dialog can still be open.
    choose("another.webm");
    expect(api.POST).toHaveBeenCalledOnce();

    fireEvent.click(remove);
    await waitFor(() =>
      expect(api.DELETE.mock.calls).toEqual([
        ["/api/v1/files/{id}/", { params: { path: { id: "file-1" } } }]
      ])
    );
    rerender(page({}, "audio-upload"));
    expect(within(container).queryByText("möte.webm")).toBeNull();
    expect(container.querySelector('input[type="file"]')).toBeTruthy();
  });

  it("keeps a recording that was added to the run until it is removed", async () => {
    fakeStorage();
    const microphone = fakeMicrophone();
    const { container, rerender } = renderInApp(page());
    fireEvent.click(screen.getByRole("button", { name: "Starta inspelning" }));
    const stop = await screen.findByRole("button", { name: "Stoppa inspelning" });
    microphone.hear("a meeting");
    fireEvent.click(stop);
    fireEvent.click(await screen.findByRole("button", { name: "Använd denna inspelning" }));

    rerender(page(loss));
    fireEvent.click(screen.getByRole("button", { name: "Kassera" }));
    fireEvent.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Kassera" })
    );
    // Only the preview is gone: what was added is on the server, and would be sent.
    const remove = screen.getByRole("button", { name: "Ta bort bilaga" });
    expect(within(container).getAllByRole("button")).toEqual([remove]);
    expect(within(container).queryByText(kept)).toBeNull();
    expect(within(container).queryByText("Spela in mötet")).toBeNull();

    fireEvent.click(remove);
    await waitFor(() => expect(api.DELETE).toHaveBeenCalledOnce());
    rerender(page());
    expect(screen.getByRole("button", { name: "Starta inspelning" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Ta bort bilaga" })).toBeNull();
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
