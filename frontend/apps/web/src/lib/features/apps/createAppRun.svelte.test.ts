import { createEneo, type App } from "@eneo/eneo-js";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const mocks = vi.hoisted(() => ({
  create: vi.fn(),
  goto: vi.fn(),
  upload: vi.fn(),
  removeUpload: vi.fn(),
  warn: vi.fn(),
  error: vi.fn()
}));
vi.mock("$lib/components/toast", () => ({ toast: { warning: mocks.warn, error: mocks.error } }));
vi.mock("$app/navigation", () => ({
  goto: mocks.goto,
  afterNavigate: vi.fn(),
  beforeNavigate: vi.fn(),
  replaceState: vi.fn()
}));
vi.mock("$app/paths", () => ({ resolve: (path: string) => path }));
vi.mock("$app/state", () => ({
  page: {
    url: new URL("https://eneo.test/"),
    state: {},
    get data() {
      return { app: opened };
    }
  }
}));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return { page: readable({ url: new URL("https://eneo.test/"), state: {} }) };
});
vi.mock("$lib/core/Eneo", () => ({
  getEneo: () => ({
    apps: { runs: { create: mocks.create, list: async () => [] } },
    files: { upload: mocks.upload, delete: mocks.removeUpload }
  })
}));
vi.mock("$lib/core/EneoSocket", () => ({ getEneoSocket: () => ({ subscribe: () => () => {} }) }));
vi.mock("$lib/features/spaces/SpacesManager", async () => {
  const { readable } = await import("svelte/store");
  const currentSpace = { routeId: "s1", name: "Kansliet", applications: { apps: [] } };
  return { getSpacesManager: () => ({ state: { currentSpace: readable(currentSpace) } }) };
});
vi.mock("$lib/features/apps/components/AppSwitcher.svelte", () => ({ default: () => {} }));

import DashboardPage from "../../../routes/(app)/dashboard/app/[appId]/+page.svelte";
import SpacePage from "../../../routes/(app)/spaces/[spaceId]/apps/[appId]/+page.svelte";

const app = (id: string, input: object = { type: "text-field" }) =>
  ({
    id,
    name: id,
    input_fields: [input],
    allowed_mimetypes: [],
    transcription_model: { usable_in_space: true }
  }) as never as App;
const textFiles = {
  type: "text-upload",
  accepted_file_types: [{ mimetype: "text/plain", size_limit: 1024, extensions: [".txt"] }],
  limit: { max_files: 10, max_size: 10240 }
};
const microphoneInput = {
  type: "audio-recorder",
  accepted_file_types: [{ mimetype: "audio/webm", size_limit: 1024, extensions: [".webm"] }],
  limit: { max_files: 1, max_size: 1024 }
};
let opened = $state.raw(app("a1"));

const field = () => page.getByRole("textbox");
const button = (name: string) => page.getByRole("button", { name, exact: true });
const tab = (name: string) => page.getByRole("tab", { name, exact: true }).or(button(name));

type AppPage = typeof SpacePage | typeof DashboardPage;

function open(AppPage: AppPage) {
  const props = () =>
    ({ data: { currentSpace: { name: "Kansliet", personal: false }, app: opened } }) as never;
  const view = render(AppPage as typeof SpacePage, props());
  view.container.style.cssText =
    "position: relative; z-index: 10; display: flex; height: 100dvh; width: 100%;";
  return {
    container: view.container,
    unmount: view.unmount,
    switchTo: async (id: string) => {
      opened = app(id);
      await view.rerender(props());
    }
  };
}

/** Opens the first app and sends in a run, whose answer the test lets come. */
async function submit(AppPage: AppPage) {
  let answer!: (run: { id: string }) => void;
  mocks.create.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const view = open(AppPage);
  await field().fill("Protokoll");
  await button(m.submit()).click();
  expect(mocks.create).toHaveBeenCalledWith(expect.objectContaining({ app: app("a1") }));
  return {
    ...view,
    created: async () => {
      answer({ id: "r1" });
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  };
}

beforeEach(() => {
  opened = app("a1");
  for (const mock of Object.values(mocks)) mock.mockReset();
});

describe.each([
  ["a space", SpacePage, "/spaces/s1/apps/a1/results/r1"],
  ["the dashboard", DashboardPage, "/dashboard/app/a1/results/r1"]
])("a run that has been sent in from %s", (_, AppPage, result) => {
  it("opens when it has been created", async () => {
    const { created } = await submit(AppPage);
    await created();
    expect(mocks.goto).toHaveBeenCalledExactlyOnceWith(result);
  });

  it("opens also when the person looks at the results meanwhile", async () => {
    const { created } = await submit(AppPage);
    await tab(m.results()).click();
    await expect.element(button(m.submit())).not.toBeInTheDocument();
    await created();
    expect(mocks.goto).toHaveBeenCalledExactlyOnceWith(result);
  });

  it("leaves another app that has been opened meanwhile alone", async () => {
    const { created, switchTo } = await submit(AppPage);
    await switchTo("a2");
    // What is entered for one app is not sent to another.
    await expect.element(field()).toHaveValue("");
    await field().fill("Avtal");
    await expect.element(button(m.submit())).toBeEnabled();

    await created();
    await expect.element(field()).toHaveValue("Avtal");
    expect(mocks.goto).not.toHaveBeenCalled();
  });

  it("does not take the person away from another page they have opened meanwhile", async () => {
    const { created, unmount } = await submit(AppPage);
    unmount();
    await created();
    expect(mocks.goto).not.toHaveBeenCalled();
  });
});

it.each([
  ["a space", SpacePage],
  ["the dashboard", DashboardPage]
])("keeps what has been entered in %s while the results are shown", async (_, AppPage) => {
  open(AppPage);
  await field().fill("Protokoll");
  await tab(m.results()).click();
  await expect.element(button(m.submit())).not.toBeInTheDocument();
  await tab(m.run()).click();
  await expect.element(field()).toHaveValue("Protokoll");
});

/** Opens an app that takes files and chooses some. */
function chooseFiles(AppPage: AppPage, count: number) {
  opened = app("a1", textFiles);
  const view = open(AppPage);
  const chosen = new DataTransfer();
  for (let n = 1; n <= count; n++)
    chosen.items.add(new File([`${n}`], `${n}.txt`, { type: "text/plain" }));
  const input = view.container.querySelector<HTMLInputElement>("input[type=file]")!;
  input.files = chosen.files;
  input.dispatchEvent(new Event("change", { bubbles: true }));
  return view;
}

/** Keep the SDK's error handling in the test. Only the network waits. */
function holdUploads() {
  const requests: XMLHttpRequest[] = [];
  vi.spyOn(XMLHttpRequest.prototype, "send").mockImplementation(function (this: XMLHttpRequest) {
    requests.push(this);
  });
  const aborted = vi.spyOn(XMLHttpRequest.prototype, "abort");
  mocks.upload.mockImplementation(createEneo({ baseUrl: "https://eneo.test" }).files.upload);
  return { requests, aborted };
}

describe.each([
  ["a space", SpacePage],
  ["the dashboard", DashboardPage]
])("files that are still being uploaded in %s", (_, AppPage) => {
  afterEach(() => void vi.restoreAllMocks());

  it("are not left out of a run", async () => {
    mocks.create.mockResolvedValue({ id: "r1" });
    const finish: (() => void)[] = [];
    mocks.upload.mockImplementation(
      ({ file }: { file: File }) =>
        new Promise((resolve) => {
          finish.push(() => resolve({ id: file.name, name: file.name, mimetype: file.type }));
        })
    );
    chooseFiles(AppPage, 2);
    await vi.waitFor(() => expect(finish).toHaveLength(2));
    finish[0]();
    await expect.element(button(m.submit())).toBeEnabled();

    await button(m.submit()).click();
    expect(mocks.warn).toHaveBeenCalledExactlyOnceWith(m.template_uploads_in_progress());
    expect(mocks.create).not.toHaveBeenCalled();

    finish[1]();
    await button(m.submit()).click();
    const files = [{ id: "1.txt" }, { id: "2.txt" }];
    expect(mocks.create).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ inputs: { files, text: null } })
    );
  });

  it("can be removed silently while another file can still fail", async () => {
    const { requests, aborted } = holdUploads();
    chooseFiles(AppPage, 2);
    await vi.waitFor(() => expect(requests).toHaveLength(2));
    const remove = button(m.remove_file({ fileName: "1.txt" }));
    await remove.click();
    await expect.element(remove).not.toBeInTheDocument();
    expect(aborted).toHaveBeenCalledOnce();
    expect(mocks.error).not.toHaveBeenCalled();

    requests[1].dispatchEvent(new Event("error"));
    await vi.waitFor(() =>
      expect(mocks.error).toHaveBeenCalledExactlyOnceWith(
        m.attachment_upload_failed({ fileName: "2.txt", reason: m.error_connecting_to_server() })
      )
    );
  });

  it("are stopped without an error when the app is left", async () => {
    const { requests, aborted } = holdUploads();
    // The first has arrived, five are on their way and one waits.
    mocks.upload.mockResolvedValueOnce({ id: "1.txt", name: "1.txt", mimetype: "text/plain" });
    const { switchTo } = chooseFiles(AppPage, 7);
    await vi.waitFor(() => expect(requests).toHaveLength(5));

    await switchTo("a2");
    await expect.element(field()).toBeVisible();

    expect(aborted).toHaveBeenCalledTimes(5);
    expect(requests).toHaveLength(5);
    expect(mocks.error).not.toHaveBeenCalled();
    expect(mocks.removeUpload).not.toHaveBeenCalled();
  });
});

describe.each([
  ["a space", SpacePage],
  ["the dashboard", DashboardPage]
])("a recording in %s", (_, AppPage) => {
  const recording = () => page.getByText(m.recording_in_progress(), { exact: true });
  const newMicrophone = () => new AudioContext().createMediaStreamDestination().stream;
  const isOn = (microphone: MediaStream) => microphone.getAudioTracks()[0].readyState === "live";

  /** Opens an app that records, in a browser with this answer about the microphone. */
  function openRecorder(answer: () => Promise<MediaStream>) {
    vi.spyOn(navigator.mediaDevices, "getUserMedia").mockImplementation(answer);
    opened = app("a1", microphoneInput);
    return open(AppPage);
  }

  /** Opens it in a browser that gives another microphone each time. */
  async function openWithMicrophones() {
    const given: MediaStream[] = [];
    openRecorder(async () => {
      given.push(newMicrophone());
      return given.at(-1)!;
    });
    await vi.waitFor(() => expect(given).toHaveLength(1));
    return given;
  }

  async function record() {
    const microphone = newMicrophone();
    const view = openRecorder(async () => microphone);
    await expect.element(recording()).not.toBeInTheDocument();
    await button(m.start_recording()).click();
    return { ...view, microphone };
  }

  afterEach(() => void vi.restoreAllMocks());

  it("goes on while the results are shown, and the tab says so until it is stopped", async () => {
    const { container, microphone } = await record();
    await tab(m.results()).click();
    await expect.element(button(m.stop_recording())).not.toBeInTheDocument();
    expect(isOn(microphone)).toBe(true);
    await expect.element(recording()).toBeVisible();
    await expectNoAxeViolations(container);

    await tab(`${m.run()} ${m.recording_in_progress()}`).click();
    await button(m.stop_recording()).click();
    await expect.element(recording()).not.toBeInTheDocument();
  });

  it("ends when another app is opened", async () => {
    const { microphone, switchTo } = await record();
    await expect.element(recording()).toBeVisible();
    await switchTo("a2");
    await expect.element(recording()).not.toBeInTheDocument();
    expect(isOn(microphone)).toBe(false);
  });

  it("is all that the microphone is on for while the results are shown", async () => {
    const given = await openWithMicrophones();
    await tab(m.results()).click();
    await vi.waitFor(() => expect(isOn(given[0])).toBe(false));

    await tab(m.run()).click();
    await button(m.start_recording()).click();
    await expect.element(button(m.stop_recording())).toBeVisible();
    expect(given.map(isOn)).toEqual([false, true]);
  });

  it("starts when the microphone comes, once, if it was asked for before that", async () => {
    const microphone = newMicrophone();
    let give!: () => void;
    const start = vi.spyOn(MediaRecorder.prototype, "start");
    openRecorder(() => new Promise((resolve) => (give = () => resolve(microphone))));
    await button(m.start_recording()).click();
    await button(m.start_recording()).click();
    expect(start).not.toHaveBeenCalled();

    give();
    await expect.element(button(m.stop_recording())).toBeVisible();
    expect(start).toHaveBeenCalledOnce();
  });

  it("discards a start granted on Results before the next layout measurement", async () => {
    const microphone = newMicrophone();
    const start = vi.spyOn(MediaRecorder.prototype, "start");
    let grant!: () => void;
    openRecorder(() => new Promise((resolve) => (grant = () => resolve(microphone))));
    await vi.waitFor(() => expect(grant).toBeDefined());
    await button(m.start_recording()).click();

    // Same turn: don't give ResizeObserver a frame to report the hidden form.
    (tab(m.results()).element() as HTMLElement).click();
    grant();
    await vi.waitFor(() => expect(start.mock.calls.length > 0 || !isOn(microphone)).toBe(true));
    expect(start).not.toHaveBeenCalled();
    expect(isOn(microphone)).toBe(false);
    await expect.element(button(m.start_recording())).not.toBeInTheDocument();
    await expect.element(recording()).not.toBeInTheDocument();
  });

  it("releases the fallback microphone on Results even while its setup is pending", async () => {
    const microphone = newMicrophone();
    let finish!: () => void;
    vi.spyOn(navigator.mediaDevices, "enumerateDevices").mockResolvedValue([]);
    vi.spyOn(microphone.getAudioTracks()[0], "applyConstraints").mockImplementation(
      () => new Promise<void>((resolve) => (finish = resolve))
    );
    let first = true;
    openRecorder(async () => {
      if (!first) return microphone;
      first = false;
      throw new DOMException("Unsupported constraints", "OverconstrainedError");
    });
    await vi.waitFor(() => expect(finish).toBeDefined());
    await button(m.start_recording()).click();
    await tab(m.results()).click();
    try {
      await vi.waitFor(() => expect(isOn(microphone)).toBe(false));
    } finally {
      finish();
    }
    await expect.element(recording()).not.toBeInTheDocument();
  });

  it("does not start by itself for a click from before the results were shown", async () => {
    const asked: { microphone: MediaStream; give: () => void }[] = [];
    const start = vi.spyOn(MediaRecorder.prototype, "start");
    openRecorder(() => {
      const microphone = newMicrophone();
      return new Promise((resolve) => asked.push({ microphone, give: () => resolve(microphone) }));
    });
    await button(m.start_recording()).click();
    await tab(m.results()).click();
    await expect.element(button(m.start_recording())).not.toBeInTheDocument();
    await tab(m.run()).click();
    await vi.waitFor(() => expect(asked).toHaveLength(2));

    asked[1].give();
    asked[0].give();
    await vi.waitFor(() => expect(isOn(asked[0].microphone)).toBe(false));
    expect(start).not.toHaveBeenCalled();

    await button(m.start_recording()).click();
    await expect.element(button(m.stop_recording())).toBeVisible();
    expect(start).toHaveBeenCalledOnce();
  });

  it("does not keep a microphone that comes after the app has been left", async () => {
    const microphone = newMicrophone();
    let give: (() => void) | undefined;
    const { switchTo } = openRecorder(
      () => new Promise((resolve) => (give = () => resolve(microphone)))
    );
    await vi.waitFor(() => expect(give).toBeDefined());
    await switchTo("a2");
    give!();
    await vi.waitFor(() => expect(isOn(microphone)).toBe(false));
  });

  it("asks for no other microphone once the results are shown", async () => {
    vi.spyOn(navigator.mediaDevices, "enumerateDevices").mockResolvedValue([]);
    let fail: (() => void) | undefined;
    openRecorder(
      () =>
        new Promise((_, reject) => {
          fail = () => reject(new DOMException("Requested device not found", "NotFoundError"));
        })
    );
    await vi.waitFor(() => expect(fail).toBeDefined());
    await tab(m.results()).click();
    await expect.element(button(m.start_recording())).not.toBeInTheDocument();
    fail!();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce();
  });

  it("can start when a microphone that was refused has been allowed", async () => {
    let isAllowed = false;
    openRecorder(async () => {
      if (isAllowed) return newMicrophone();
      throw new DOMException("Permission denied", "NotAllowedError");
    });
    const refusal = page.getByText(m.recording_error_permission());
    await expect.element(refusal).toBeVisible();
    await button(m.start_recording()).click();
    await expect.element(refusal).toBeVisible();

    isAllowed = true;
    await button(m.start_recording()).click();
    await expect.element(button(m.stop_recording())).toBeVisible();
    await expect.element(refusal).not.toBeInTheDocument();
  });

  it("can start with another microphone when the first one has been unplugged", async () => {
    const given = await openWithMicrophones();
    given[0].getAudioTracks()[0].stop();
    await button(m.start_recording()).click();
    await expect.element(button(m.stop_recording())).toBeVisible();
    expect(given.map(isOn)).toEqual([false, true]);
  });

  it("still says that it could not start when the results have been shown", async () => {
    vi.spyOn(MediaRecorder.prototype, "start").mockImplementation(() => {
      throw new Error("not supported");
    });
    await record();
    await expect.element(page.getByText(m.recording_error())).toBeVisible();
    await tab(m.results()).click();
    await expect.element(page.getByText(m.recording_error())).not.toBeVisible();
    await tab(m.run()).click();
    await expect.element(page.getByText(m.recording_error())).toBeVisible();
  });
});
