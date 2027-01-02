import type { App } from "@eneo/eneo-js";
import { flushSync } from "svelte";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../../../../../../../app.css";
import { m } from "$lib/paraglide/messages";
import { expectNoAxeViolations } from "$lib/test/axe";

const opened = vi.hoisted(() => ({ app: undefined as unknown }));
vi.mock("$app/navigation", () => ({ goto: vi.fn() }));
vi.mock("$app/state", () => ({ page: { data: opened } }));
vi.mock("$lib/core/Eneo", () => ({ getEneo: () => ({}) }));
vi.mock("$lib/features/spaces/SpacesManager", async () => {
  const { readable } = await import("svelte/store");
  return { getSpacesManager: () => ({ state: { currentSpace: readable({ routeId: "s1" }) } }) };
});

import DashboardAppRunView from "../../../../../dashboard/app/[appId]/DashboardAppRunView.svelte";
import AppRunView from "./AppRunView.svelte";

const whisper = { id: "whisper", name: "Whisper", usable_in_space: true };
const getUserMedia = vi.spyOn(navigator.mediaDevices, "getUserMedia");

beforeEach(() => {
  // The person has not answered the browser's question yet.
  getUserMedia.mockReset().mockReturnValue(new Promise(() => {}));
});

describe.each([
  ["a space", AppRunView],
  ["the dashboard", DashboardAppRunView]
])("an app opened from %s", (_, RunView) => {
  function open(type: App["input_fields"][number]["type"], models: Partial<App>) {
    opened.app = {
      id: "a1",
      name: "Protokoll",
      input_fields: [{ type, accepted_file_types: [], limit: { max_files: 1, max_size: 1000 } }],
      completion_model: { id: "gpt", name: "GPT" },
      transcription_model: whisper,
      ...models
    };
    const { container, unmount } = render(RunView, { props: { runActive: true } });
    return {
      container,
      unmount,
      filePickers: () => container.querySelectorAll("input[type=file]").length,
      dragFilesIn() {
        container
          .querySelector("div")!
          .dispatchEvent(new DragEvent("dragenter", { bubbles: true }));
        flushSync();
      }
    };
  }
  const dropArea = page.getByText(m.drop_files_here_upload({ appName: "Protokoll" }));

  it.each([
    ["no transcription model", { transcription_model: null }, m.eneo_error_9100()],
    [
      "a transcription model the space refuses",
      { transcription_model: { ...whisper, usable_in_space: false } },
      m.eneo_error_9100()
    ],
    ["no AI model", { completion_model: null }, m.no_completion_model_description()]
  ] as const)("says so before it takes audio, when it has %s", async (_, models, reason) => {
    const recorder = open("audio-recorder", models as Partial<App>);
    await expect.element(page.getByText(reason)).toBeVisible();
    expect(getUserMedia).not.toHaveBeenCalled();
    await expectNoAxeViolations(recorder.container);
    recorder.unmount();

    const upload = open("audio-upload", models as Partial<App>);
    await expect.element(page.getByText(reason)).toBeVisible();
    expect(upload.filePickers()).toBe(0);
    upload.dragFilesIn();
    await expect.element(dropArea).not.toBeInTheDocument();
  });

  it("takes audio with a transcription model it may use", async () => {
    const recorder = open("audio-recorder", {});
    await expect.poll(() => getUserMedia).toHaveBeenCalled();
    recorder.unmount();

    const upload = open("audio-upload", {});
    expect(upload.filePickers()).toBe(1);
    upload.dragFilesIn();
    await expect.element(dropArea).toBeVisible();
  });

  it("takes text without a transcription model", async () => {
    open("text-field", { transcription_model: null });
    await page.getByRole("textbox").fill("Korta texten");
    await expect.element(page.getByRole("button", { name: m.submit() })).toBeEnabled();
  });
});
