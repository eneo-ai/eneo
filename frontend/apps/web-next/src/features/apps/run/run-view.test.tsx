// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { router } from "@/test/navigation";
import { renderInApp } from "@/test/render";
import type { App } from "../apps";
import { RunView } from "./run-view";
import { expectNoAxeViolations } from "@/test/axe";

const api = vi.hoisted(() => ({ POST: vi.fn(), DELETE: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@/features/jobs/use-jobs", () => ({ useJobs: () => ({ trackJob: vi.fn() }) }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const limit = { max_files: 2, max_size: 10_000_000 };
const pdf = { mimetype: "application/pdf", size_limit: 10_000_000, extensions: ["pdf"] };

function app(
  fields: Pick<App["input_fields"][number], "type">[],
  transcriptionModel: object | null = { id: "model-2", name: "whisper", usable_in_space: true }
): App {
  return {
    id: "app-1",
    name: "Sammanfattaren",
    description: null,
    input_fields: fields.map(({ type }) => ({ type, limit, accepted_file_types: [pdf] })),
    completion_model: { id: "model-1", name: "gpt-5" },
    transcription_model: transcriptionModel
  } as unknown as App;
}

it("shows missing input at the inputs on submit, and moves focus to the first", async () => {
  api.POST.mockResolvedValue({ data: { id: "run-1" }, response: new Response("{}") });
  renderInApp(
    <RunView runActive app={app([{ type: "text-field" }])} resultHref={(id) => `/runs/${id}`} />
  );

  const submit = screen.getByRole("button", { name: "Kör appen" });
  expect(submit.hasAttribute("disabled")).toBe(false);
  fireEvent.click(submit);

  const question = screen.getByRole("textbox", { name: "Skriv din fråga här" });
  expect(document.activeElement).toBe(question);
  const inputs = screen.getByRole("group", { name: "Indata" });
  expect(inputs.getAttribute("aria-invalid")).toBe("true");
  expect(document.getElementById(inputs.getAttribute("aria-describedby") ?? "")?.textContent).toBe(
    "Indata krävs för att köra denna app"
  );
  expect(api.POST).not.toHaveBeenCalled();

  fireEvent.change(question, { target: { value: "Sammanfatta protokollet" } });
  expect(inputs.getAttribute("aria-invalid")).toBeNull();
  fireEvent.click(submit);
  await waitFor(() =>
    expect(api.POST).toHaveBeenCalledWith("/api/v1/apps/{id}/runs/", {
      params: { path: { id: "app-1" } },
      body: { files: [], text: "Sammanfatta protokollet" }
    })
  );
});

it.each([
  ["opens a run's result when the run has been created", false],
  ["leaves someone who has gone to another page meanwhile where they are", true]
])("%s", async (_, leaves) => {
  let created: (value: unknown) => void = () => {};
  api.POST.mockReturnValueOnce(new Promise((resolve) => (created = resolve)));
  const { unmount } = renderInApp(
    <RunView runActive app={app([{ type: "text-field" }])} resultHref={(id) => `/runs/${id}`} />
  );
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Sammanfatta protokollet" } });
  fireEvent.click(screen.getByRole("button", { name: "Kör appen" }));
  await screen.findByRole("button", { name: "Startar…" });

  if (leaves) unmount();
  created({ data: { id: "run-1" }, response: new Response("{}") });
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));

  expect(router.push.mock.calls).toEqual(leaves ? [] : [["/runs/run-1"]]);
});

it("moves focus to an upload input's file picker when it is the first input", () => {
  renderInApp(
    <RunView runActive app={app([{ type: "text-upload" }])} resultHref={(id) => `/runs/${id}`} />
  );

  fireEvent.click(screen.getByRole("button", { name: "Kör appen" }));

  const group = screen.getByRole("group", { name: "Indata" });
  expect(document.activeElement?.tagName).toBe("BUTTON");
  expect(group.contains(document.activeElement)).toBe(true);
  expect(api.POST).not.toHaveBeenCalled();
});

it("asks to wait while a file uploads, and keeps focus on a busy submit", async () => {
  let uploaded: (value: unknown) => void = () => {};
  let created: (value: unknown) => void = () => {};
  api.POST.mockImplementation((path: string) =>
    path === "/api/v1/files/"
      ? new Promise((resolve) => {
          uploaded = resolve;
        })
      : new Promise((resolve) => {
          created = resolve;
        })
  );
  const { container } = renderInApp(
    <RunView runActive app={app([{ type: "text-upload" }])} resultHref={(id) => `/runs/${id}`} />
  );
  const picker = container.querySelector<HTMLInputElement>('input[type="file"]')!;
  fireEvent.change(picker, {
    target: { files: [new File(["%PDF"], "protokoll.pdf", { type: "application/pdf" })] }
  });
  await screen.findByText("protokoll.pdf");

  const submit = screen.getByRole("button", { name: "Kör appen" });
  submit.focus();
  fireEvent.click(submit);
  const notice = await screen.findByText("Vänta tills filerna har laddats upp.");
  expect(notice.getAttribute("role")).toBe("status");
  expect(document.activeElement).toBe(submit);
  expect(api.POST).toHaveBeenCalledTimes(1);

  uploaded({ data: { id: "file-1" }, response: new Response("{}") });
  await waitFor(() => expect(notice.textContent).toBe(""));
  fireEvent.click(submit);
  const busy = await screen.findByRole("button", { name: "Startar…" });
  expect(busy).toBe(submit);
  expect(busy.getAttribute("aria-busy")).toBe("true");
  expect(document.activeElement).toBe(busy);
  fireEvent.click(busy);
  expect(api.POST).toHaveBeenCalledTimes(2);
  created({ data: { id: "run-1" }, response: new Response("{}") });
});

const drag = (files: File[] = []) => ({ dataTransfer: { types: ["Files"], files, items: [] } });
// Any element inside the page-drop area takes the events (they bubble to its handlers); the card
// has no heading of its own, the page's h1 names the app.
const dropArea = () => screen.getByRole("group", { name: "Åtgärder för appen" });

it("shows a named page overlay outside the picker and uploads once when dropped over the picker", async () => {
  api.POST.mockResolvedValue({ data: { id: "file-1" }, response: new Response("{}") });
  const { container } = renderInApp(
    <RunView runActive app={app([{ type: "text-upload" }])} resultHref={(id) => `/runs/${id}`} />
  );
  const title = dropArea();
  fireEvent.dragEnter(title, drag());
  expect(
    within(container).getByText("Släpp filer här för att ladda upp dem till Sammanfattaren")
  ).toBeTruthy();
  fireEvent.dragLeave(title, drag());
  expect(
    within(container).queryByText("Släpp filer här för att ladda upp dem till Sammanfattaren")
  ).toBeNull();
  const picker = screen.getByRole("button", { name: /Ladda upp/ });
  fireEvent.dragEnter(picker, drag());
  fireEvent.drop(picker, drag([new File(["%PDF"], "protocol.pdf", { type: "application/pdf" })]));
  await screen.findByText("protocol.pdf");
  expect(api.POST).toHaveBeenCalledTimes(1);
  expect(
    within(container).queryByText("Släpp filer här för att ladda upp dem till Sammanfattaren")
  ).toBeNull();
});

it("uses the first upload field's rules for a page drop", async () => {
  api.POST.mockResolvedValue({ data: { id: "file-1" }, response: new Response("{}") });
  const configured = app([
    { type: "text-field" },
    { type: "text-upload" },
    { type: "image-upload" }
  ]);
  configured.input_fields[2]!.accepted_file_types = [
    { mimetype: "image/png", extensions: ["png"], size_limit: 1000 }
  ];
  renderInApp(<RunView runActive app={configured} resultHref={(id) => `/runs/${id}`} />);
  const title = dropArea();
  fireEvent.drop(title, drag([new File(["%PDF"], "first.pdf", { type: "application/pdf" })]));
  await screen.findAllByText("first.pdf");
  await act(async () =>
    fireEvent.drop(title, drag([new File(["png"], "second.png", { type: "image/png" })]))
  );
  expect(api.POST).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("second.png")).toBeNull();
});

it.each(["text-field", "audio-recorder"] as const)("does not enable page drop for %s", (type) => {
  const { container } = renderInApp(
    <RunView runActive app={app([{ type }])} resultHref={(id) => `/runs/${id}`} />
  );
  const title = dropArea();
  fireEvent.dragEnter(title, drag());
  fireEvent.drop(title, drag([new File(["%PDF"], "ignored.pdf", { type: "application/pdf" })]));
  expect(
    within(container).queryByText("Släpp filer här för att ladda upp dem till Sammanfattaren")
  ).toBeNull();
  expect(api.POST).not.toHaveBeenCalled();
});

it("does not enable page drop without a completion model", () => {
  const configured = app([{ type: "text-upload" }]);
  configured.completion_model = null;
  const { container } = renderInApp(
    <RunView runActive app={configured} resultHref={(id) => `/runs/${id}`} />
  );
  fireEvent.dragEnter(container.firstElementChild!, drag());
  expect(
    within(container).queryByText("Släpp filer här för att ladda upp dem till Sammanfattaren")
  ).toBeNull();
});

it.each([
  ["audio-recorder", "has no model", null],
  ["audio-upload", "has no model", null],
  [
    "audio-recorder",
    "has a model it may not use in the space",
    { id: "model-2", name: "whisper", usable_in_space: false }
  ]
] as const)("takes no %s when the app %s, but says what it needs", async (type, _, model) => {
  const { container } = renderInApp(
    <RunView runActive app={app([{ type }], model)} resultHref={(id) => `/runs/${id}`} />
  );
  expect(
    screen.getByText(
      "Appen tar emot ljud men har ingen transkriptionsmodell som får användas i denna yta. Den som kan redigera appen behöver välja en. Om det inte finns någon att välja behöver en administratör aktivera en för ytan."
    )
  ).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  fireEvent.dragEnter(container.firstElementChild!, drag());
  expect(
    within(container).queryByText("Släpp filer här för att ladda upp dem till Sammanfattaren")
  ).toBeNull();
  await expectNoAxeViolations(container);
});

it("runs an app that takes no audio without a transcription model", () => {
  renderInApp(
    <RunView
      runActive
      app={app([{ type: "text-field" }], null)}
      resultHref={(id) => `/runs/${id}`}
    />
  );
  expect(screen.getByRole("textbox", { name: "Skriv din fråga här" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Kör appen" })).toBeTruthy();
});

it("does not repeat the app's name: the page's own heading names it", () => {
  renderInApp(
    <RunView runActive app={app([{ type: "text-field" }])} resultHref={(id) => `/runs/${id}`} />
  );
  expect(screen.queryByText("Sammanfattaren")).toBeNull();
  expect(screen.queryByRole("heading")).toBeNull();
});

it("keeps the run button in the group a phone docks under the thumb", () => {
  renderInApp(
    <RunView runActive app={app([{ type: "text-field" }])} resultHref={(id) => `/runs/${id}`} />
  );
  const docked = screen.getByRole("group", { name: "Åtgärder för appen" });
  expect(within(docked).getByRole("button", { name: "Kör appen" })).toBeTruthy();
});

it("starts the card on the page's left line from 768 px, under the heading and the tabs", () => {
  renderInApp(
    <RunView runActive app={app([{ type: "text-field" }])} resultHref={(id) => `/runs/${id}`} />
  );
  // Not a centred card floating in bands of its own: the page's line, no inset.
  const surface = screen.getByRole("group", { name: "Indata" }).closest(".flex-1")!;
  expect(surface.className).toContain("wide:items-start");
  expect(surface.className).toContain("wide:px-0");
});
