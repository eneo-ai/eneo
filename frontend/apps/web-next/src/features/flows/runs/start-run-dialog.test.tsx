// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { focusManager, onlineManager } from "@tanstack/react-query";
import { useImperativeHandle, useState } from "react";
import { IntlProvider } from "use-intl";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { initializeBrowserSession, SESSION_GENERATION_HEADER } from "@/lib/api/refusal";
import en from "@/lib/i18n/messages/en.json";
import messages from "@/lib/i18n/messages/sv.json";
import { toast } from "@/lib/toast";
import { expectNoAxeViolations } from "@/test/axe";
import { recordAnnouncements, renderInApp } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { flowPermissions, makeFlow, makeStep } from "../flow-fixtures";
import type { FlowStep } from "../flows-api";
import { makeContract, makeInput, makeRunDetail, makeRunSummary } from "./run-fixtures";
import * as runsApi from "./runs-api";
import { runKeys, type RunContract, type RunPublic } from "./runs-api";
import { MAX_JSON_SOURCE_BYTES } from "./structured-input";

const api = vi.hoisted(() => ({
  routes: {} as Record<string, (init: never) => { status?: number; body: unknown }>,
  stub: null as unknown as ReturnType<typeof import("../editor/testing/fixtures").apiStub>
}));

vi.mock("@/lib/api/browser", async () => {
  const { apiStub: makeStub } = await import("../editor/testing/fixtures");
  api.stub = makeStub(new Proxy({}, { get: (_target, key: string) => api.routes[key] }));
  return { browserApi: api.stub.client };
});

// The core's upload timeout policy as it is; a test can say one of its timeouts ran out.
const timeouts = vi.hoisted(() => ({
  fire: null as null | ((event: { reason: string; timeoutMs: number }) => void)
}));
vi.mock("@eneo/eneo-js/flows/runtime-upload-policy", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@eneo/eneo-js/flows/runtime-upload-policy")>();
  return {
    ...actual,
    createFlowRuntimeUploadTimeoutController: (
      params: Parameters<typeof actual.createFlowRuntimeUploadTimeoutController>[0]
    ) => {
      timeouts.fire = params.onTimeout as typeof timeouts.fire;
      return actual.createFlowRuntimeUploadTimeoutController(params);
    }
  };
});

import { measureAudioSeconds } from "./audio-length";

vi.mock("./audio-length", () => ({ measureAudioSeconds: vi.fn(async () => null) }));

import { JsonInputGuidance } from "./json-input-guidance";
import * as recorder from "./recording/run-recorder";
import { StartRunDialog } from "./start-run-dialog";

const CONTRACT = "GET /api/v1/flows/{id}/run-contract/";
const START = "POST /api/v1/flows/{id}/runs/";
const LIST = "GET /api/v1/flows/{id}/runs/";
const DETAIL = "GET /api/v1/flows/{id}/runs/{run_id}/";
const RUN_LABEL = new RegExp(`^${messages.flow_run_extras_run_label}`);
const NO_INPUT = messages.flow_runs_start_no_input_title;

/** Answers runtime uploads as the core does, at once. */
class FakeUpload {
  static sent: {
    url: string;
    body: FormData;
    finish: (hasText?: boolean) => void;
    fail: () => void;
  }[] = [];
  /** Holds every upload unanswered, as a connection that has stopped. */
  static hold = false;
  status = 0;
  responseText = "";
  upload = { onprogress: null as ((event: ProgressEvent) => void) | null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  private url = "";
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  getAllResponseHeaders() {
    return `${SESSION_GENERATION_HEADER}: session-a\r\n`;
  }
  abort() {}
  send(body: FormData) {
    const finish = (hasText?: boolean) => {
      this.status = 201;
      const file = body.get("upload_file") as File;
      this.responseText = JSON.stringify({
        id: `file-${sequence}`,
        name: file.name,
        mimetype: file.type,
        size: file.size,
        has_text: hasText
      });
      this.onload?.();
    };
    const sequence = FakeUpload.sent.push({
      url: this.url,
      body,
      finish,
      fail: () => this.onerror?.()
    });
    if (!FakeUpload.hold) queueMicrotask(finish);
  }
}

const contract = makeContract({
  published_flow_version: 4,
  form_fields: [
    { name: "arende", label: "Ärende", type: "text", required: true, order: 1 },
    { name: "prio", label: "Prioritet", type: "select", options: ["Hög", "Låg"], order: 2 }
  ],
  steps_requiring_input: [makeInput({ step_id: "step-1", label: "Brevet", required: true })]
});

/** Document order is also the tab order for these controls. */
const before = (first: Element, second: Element) =>
  Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING);

function Harness({
  onStarted,
  metadata = null,
  steps,
  canEdit
}: {
  onStarted: (run: RunPublic) => void;
  metadata?: Record<string, unknown> | null;
  steps?: FlowStep[];
  canEdit: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Kör
      </button>
      <StartRunDialog
        flow={makeFlow({
          published_version: 4,
          permissions: flowPermissions({ can_edit: canEdit }),
          metadata_json: metadata,
          ...(steps && { steps })
        })}
        open={open}
        onOpenChange={setOpen}
        onStarted={onStarted}
      />
    </>
  );
}

async function openDialog(
  withContract: RunContract = contract,
  metadata: Record<string, unknown> | null = null,
  steps?: FlowStep[],
  canEdit = true
) {
  api.routes[CONTRACT] = () => ({ body: withContract });
  const onStarted = vi.fn();
  const { queryClient } = renderInApp(
    <Harness onStarted={onStarted} metadata={metadata} steps={steps} canEdit={canEdit} />
  );
  fireEvent.click(screen.getByRole("button", { name: "Kör" }));
  const dialog = await screen.findByRole("dialog", { name: "Kör Medborgarbrev" });
  if (withContract.requires_json_input && !withContract.json_input) {
    await within(dialog).findByText(messages.flow_runs_json_input_title);
  } else {
    await within(dialog).findByRole("button", { name: messages.flow_runs_summary_next });
  }
  return { dialog, onStarted, queryClient };
}

function button(dialog: HTMLElement, name: string) {
  return within(dialog).getByRole("button", { name });
}

function pickFile(dialog: HTMLElement, ...files: File[]) {
  const input = dialog.querySelector<HTMLInputElement>("input[type=file]");
  if (!input) throw new Error("No file input");
  fireEvent.change(input, { target: { files } });
}

function holdNextDuration() {
  let finish!: (seconds: number) => void;
  vi.mocked(measureAudioSeconds).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    })
  );
  return finish;
}

beforeEach(async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        new Response(null, { status: 204, headers: { [SESSION_GENERATION_HEADER]: "session-a" } })
      )
  );
  await initializeBrowserSession();
  api.routes = {};
  FakeUpload.sent = [];
  FakeUpload.hold = false;
  timeouts.fire = null;
  vi.stubGlobal("XMLHttpRequest", FakeUpload);
});

afterEach(() => {
  cleanup();
  api.stub.calls.length = 0;
  vi.unstubAllGlobals();
});

describe("StartRunDialog", () => {
  it("builds the form from the run contract", async () => {
    const { dialog } = await openDialog();
    expect(within(dialog).getByLabelText(/^Ärende/)).toBeTruthy();
    expect(within(dialog).getByText(/^Brevet/)).toBeTruthy();
    expect(within(dialog).getByText(/Högst 3 filer · Max 10 MB per fil · PDF/)).toBeTruthy();
    await expectNoAxeViolations(document.body);
  });

  it("says what is missing at each field and moves focus to the first", async () => {
    const { dialog } = await openDialog();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));

    expect(await within(dialog).findByText("Fyll i ”Ärende”.")).toBeTruthy();
    expect(within(dialog).getByText("Lägg till en fil i Brevet.")).toBeTruthy();
    const field = within(dialog).getByLabelText(/^Ärende/);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(field);
    expect(api.stub.calls.filter((call) => call.method === "POST")).toEqual([]);
    await expectNoAxeViolations(document.body);
  });

  it("refuses a file the step cannot take before sending it", async () => {
    const { dialog } = await openDialog();
    pickFile(dialog, new File(["x"], "bild.png", { type: "image/png" }));
    pickFile(
      dialog,
      new File([new Uint8Array(11 * 1024 * 1024)], "stor.pdf", { type: "application/pdf" })
    );

    expect(await within(dialog).findByText(/stor\.pdf/)).toBeTruthy();
    expect(within(dialog).getByText(/större än 10 MB/)).toBeTruthy();
    expect(FakeUpload.sent).toEqual([]);
  });

  it.each(["audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"])(
    "uploads WAV declared as %s through the contract-backed file picker",
    async (mimetype) => {
      const { dialog } = await openDialog({
        ...contract,
        steps_requiring_input: [
          makeInput({
            input_format: "audio",
            max_files: null,
            accepted_mimetypes: ["audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"]
          })
        ]
      });
      const file = new File(["RIFF....WAVEfmt "], "meeting.wav", { type: mimetype });
      pickFile(dialog, file);

      expect(await within(dialog).findByText(/Uppladdad/)).toBeTruthy();
      expect(FakeUpload.sent[0]?.body.get("upload_file")).toBe(file);
      expect(within(dialog).getByText(/Max 10 MB per fil · WAV/)).toBeTruthy();
    }
  );

  it("keeps a pending upload neutral after a required-file error and leaves focus at review", async () => {
    const { dialog } = await openDialog(makeContract({ steps_requiring_input: [makeInput()] }));
    const next = button(dialog, messages.flow_runs_summary_next);
    fireEvent.click(next);
    await within(dialog).findByText(/Lägg till en fil/);
    FakeUpload.hold = true;
    pickFile(dialog, new File(["scan"], "scan.pdf", { type: "application/pdf" }));
    await within(dialog).findByText(/Laddar upp/);
    next.focus();
    fireEvent.click(next);
    expect(document.activeElement).toBe(next);
    expect(within(dialog).getByText(/vänta tills uppladdningen är klar/i)).toBeTruthy();
    expect(dialog.querySelector('[aria-invalid="true"]')).toBeNull();
    expect(within(dialog).queryByText(/Lägg till en fil/)).toBeNull();
    expect(
      within(dialog).queryByRole("button", { name: messages.flow_runs_start_submit })
    ).toBeNull();
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(1));
    act(() => FakeUpload.sent[0]!.finish(true));
    await within(dialog).findByText(/Uppladdad/);
    expect(within(dialog).queryByText(/vänta tills uppladdningen är klar/i)).toBeNull();
    expect(document.activeElement).toBe(next);
  });

  async function singleDocument(requiresText = true) {
    const { dialog, onStarted } = await openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({ max_files: 1, requires_text_per_document: requiresText })
        ]
      })
    );
    FakeUpload.hold = true;
    const pick = async (name: string, contents = "pdf") => {
      const index = FakeUpload.sent.length;
      pickFile(dialog, new File([contents], name, { type: "application/pdf" }));
      await waitFor(() => expect(FakeUpload.sent).toHaveLength(index + 1));
      return FakeUpload.sent[index]!;
    };
    return { dialog, onStarted, view: within(dialog), pick };
  }

  async function refusedReplacement(name: string) {
    const { dialog, view, pick, onStarted } = await singleDocument();
    const original = await pick("brev.pdf");
    act(() => original.finish(true));
    await view.findByText(/Uppladdad/);
    const replacement = await pick(name);
    act(() => replacement.finish(false));
    await view.findByText(messages.flow_runs_document_replacement_refused);
    return { dialog, view, onStarted };
  }

  it("starts with the original after dismissing a replacement without readable text", async () => {
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, view, onStarted } = await refusedReplacement("scan.pdf");
    expect(view.getByText(messages.flow_runs_document_kept)).toBeTruthy();
    expect(button(dialog, "Ladda ner brev.pdf")).toBeTruthy();
    expect(view.queryByRole("button", { name: "Ladda ner scan.pdf" })).toBeNull();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(view.queryByRole("button", { name: messages.flow_runs_start_submit })).toBeNull();
    expect(document.activeElement).toBe(view.getByText("scan.pdf").closest("li"));
    await expectNoAxeViolations(document.body);

    fireEvent.click(
      view.getByRole("button", {
        name: messages.flow_runs_document_remove_refused,
        description: "scan.pdf"
      })
    );
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    const start = api.stub.calls.find((call) => `${call.method} ${call.path}` === START);
    expect(start?.init.body).toMatchObject({ step_inputs: { "step-1": { file_ids: ["file-1"] } } });
    const deleted = api.stub.calls.filter((call) => call.method === "DELETE");
    expect(deleted.map((call) => call.init.params?.path?.file_id)).toEqual(["file-2"]);
  });

  it.each(["text", "size"])(
    "keeps the original when a refresh tightens the %s requirement during replacement",
    async (rule) => {
      const { dialog, view, pick, onStarted } = await singleDocument(false);
      const original = await pick("brev.pdf");
      act(() => original.finish(true));
      await view.findByText(/Uppladdad/);
      api.routes[START] = () => ({
        status: 400,
        body: { code: "flow_run_stale_version", message: "Republished" }
      });
      api.routes[CONTRACT] = () => ({ status: 503, body: { message: "Busy" } });
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      fireEvent.click(button(dialog, messages.flow_runs_start_submit));
      await view.findByText(messages.query_error_refresh_title);

      const replacement = await pick("scan.pdf", "longer");
      api.routes[CONTRACT] = () => ({
        body: makeContract({
          published_flow_version: 5,
          steps_requiring_input: [
            makeInput({
              max_files: 1,
              requires_text_per_document: true,
              max_file_size_bytes: rule === "size" ? 5 : 1000
            })
          ]
        })
      });
      fireEvent.click(view.getByRole("button", { name: /^Försök igen/ }));
      await view.findByText(messages.flow_runs_document_required_hint, { exact: false });
      act(() => replacement.finish(rule === "size"));
      await view.findByText(
        rule === "size" ? /Filen är större än/ : messages.flow_runs_document_replacement_refused
      );

      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      expect(view.getByText(messages.flow_runs_document_kept)).toBeTruthy();
      fireEvent.click(button(dialog, messages.flow_runs_document_remove_refused));
      api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      fireEvent.click(button(dialog, messages.flow_runs_start_submit));
      await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
      const starts = api.stub.calls.filter((call) => `${call.method} ${call.path}` === START);
      expect(starts[1]?.init.body).toMatchObject({
        expected_flow_version: 5,
        step_inputs: { "step-1": { file_ids: ["file-1"] } }
      });
      const deleted = api.stub.calls.filter((call) => call.method === "DELETE");
      expect(deleted.map((call) => call.init.params?.path?.file_id)).toEqual(["file-2"]);
    }
  );

  it("does not select a refused namesake when the original is removed", async () => {
    const { dialog, view } = await refusedReplacement("brev.pdf");
    fireEvent.click(button(dialog, "Ta bort brev.pdf"));
    expect(view.queryByText(messages.flow_runs_document_kept)).toBeNull();
    expect(view.getByText(messages.flow_runs_document_replace)).toBeTruthy();
    expect(view.queryByRole("button", { name: "Ladda ner brev.pdf" })).toBeNull();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(document.activeElement).toBe(view.getByText("brev.pdf").closest("li"));
    expect(view.queryByText(messages.flow_runs_document_remove_refused)).toBeNull();
    expect(view.getByText(messages.flow_runs_document_needs_text)).toBeTruthy();
    fireEvent.click(button(dialog, "Ta bort brev.pdf"));
    await view.findByText(/Lägg till en fil/);
    expect(view.queryByRole("button", { name: messages.flow_runs_start_submit })).toBeNull();
  });

  it("ignores a late upload and accepts a new choice after a retried replacement lacks text", async () => {
    const { dialog, view, pick } = await singleDocument();
    const original = await pick("brev.pdf");
    const stale = await pick("gammal.pdf");
    const replacement = await pick("scan.pdf");
    act(() => replacement.fail());
    const retry = messages.flow_transcript_upload_retry.replace("{name}", "scan.pdf");
    fireEvent.click(await view.findByRole("button", { name: retry }));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(4));
    act(() => FakeUpload.sent[3]!.finish(false));
    await view.findByText(messages.flow_runs_document_replacement_refused);
    act(() => {
      stale.finish(true);
      original.finish(true);
    });
    await view.findByRole("button", { name: "Ladda ner brev.pdf" });
    expect(view.queryByText("gammal.pdf")).toBeNull();
    expect(view.queryByRole("button", { name: retry })).toBeNull();

    const next = await pick("ny.pdf");
    act(() => next.finish(true));
    await view.findByRole("button", { name: "Ladda ner ny.pdf" });
    expect(view.queryByText("brev.pdf")).toBeNull();
    expect(view.queryByText("scan.pdf")).toBeNull();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByRole("region", { name: messages.flow_runs_summary_title });
  });

  it("checks a shared file against each receiving step and keeps the warning at review", async () => {
    const { dialog } = await openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({ label: "Bilagor", input_format: "file", requires_text_per_document: true }),
          makeInput({
            step_id: "step-2",
            step_order: 2,
            label: "Beslut"
          })
        ]
      })
    );
    FakeUpload.hold = true;
    pickFile(dialog, new File(["scan"], "scan.pdf", { type: "application/pdf" }));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(1));
    act(() => FakeUpload.sent[0]!.finish(false));
    fireEvent.click(
      await within(dialog).findByRole("button", { name: messages.flow_runs_reuse_upload })
    );
    fireEvent.click(await screen.findByRole("menuitem", { name: /scan.pdf/ }));
    await within(dialog).findByText(messages.flow_runs_document_needs_text);
    expect(
      within(dialog).getByText(
        "Ta bort den markerade filen och välj en annan fil för att fortsätta."
      )
    ).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(
      within(dialog).queryByRole("button", { name: messages.flow_runs_start_submit })
    ).toBeNull();
    expect(api.stub.calls.some(({ method }) => method === "POST")).toBe(false);
    const first = within(within(dialog).getByRole("group", { name: /Bilagor/ }));
    expect(document.activeElement).toBe(first.getByText("scan.pdf").closest("li"));
    await expectNoAxeViolations(document.body);
    fireEvent.click(first.getByRole("button", { name: "Ta bort scan.pdf" }));
    expect(first.queryByRole("button", { name: messages.flow_runs_reuse_upload })).toBeNull();
    pickFile(dialog, new File(["text"], "text.pdf", { type: "application/pdf" }));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(2));
    act(() => FakeUpload.sent[1]!.finish(true));
    await first.findByText(/Uppladdad/);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = within(
      await within(dialog).findByRole("region", { name: messages.flow_runs_summary_title })
    );
    expect(summary.getByText("scan.pdf").closest("li")?.textContent).toContain(
      messages.flow_runs_document_text_missing_still_included
    );
    expect(summary.getByText("text.pdf").closest("li")?.textContent).not.toContain(
      messages.flow_runs_document_text_missing_still_included
    );
    await expectNoAxeViolations(document.body);
  });

  it("keeps a shared upload until its last field is cleared", async () => {
    const { dialog } = await openDialog(
      makeContract({
        published_flow_version: 4,
        tool_step_orders: [3],
        steps_requiring_input: [
          makeInput({ label: "Bilagor" }),
          makeInput({ step_id: "step-2", step_order: 2, label: "Bilagor" })
        ]
      })
    );
    const deleteFile = vi.fn(() => ({ body: null }));
    api.routes["DELETE /api/v1/flows/{id}/runtime-files/{file_id}/"] = deleteFile;
    pickFile(dialog, new File(["a"], "brev.pdf", { type: "application/pdf" }));
    fireEvent.click(
      await within(dialog).findByRole("button", { name: messages.flow_runs_reuse_upload })
    );
    fireEvent.click(await screen.findByRole("menuitem", { name: /brev.pdf/ }));
    const remove = () => within(dialog).getAllByRole("button", { name: "Ta bort brev.pdf" });
    await waitFor(() => expect(remove()).toHaveLength(2));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = within(
      within(dialog).getByRole("region", { name: messages.flow_runs_summary_title })
    );
    expect(summary.getByText("Steg 1 · Bilagor")).toBeTruthy();
    expect(summary.getByText("Steg 2 · Bilagor")).toBeTruthy();
    expect(summary.getByText("Samma fil som i steg 1. Storleken räknas per steg.")).toBeTruthy();
    expect(summary.getByText("Verktygsanrop i steg 3")).toBeTruthy();
    fireEvent.click(button(dialog, "Tillbaka"));
    fireEvent.click(remove()[0]!);
    expect(deleteFile).not.toHaveBeenCalled();
    expect(FakeUpload.sent).toHaveLength(1);
    fireEvent.click(remove()[0]!);
    await waitFor(() => expect(deleteFile).toHaveBeenCalledTimes(1));
  });

  it("keeps an unchecked audio file in the form and ignores its result after removal", async () => {
    const { dialog } = await openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({
            input_format: "audio",
            accepted_mimetypes: ["audio/wav"],
            max_duration_seconds: 60
          })
        ]
      })
    );
    const wav = (name: string) => new File(["RIFF"], name, { type: "audio/wav" });
    pickFile(dialog, wav("one.wav"));
    await within(dialog).findByText(/Uppladdad/);
    const finish = holdNextDuration();
    pickFile(dialog, wav("two.wav"));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(within(dialog).getByText(messages.flow_runs_checking_audio)).toBeTruthy();
    expect(within(dialog).queryByText(messages.flow_runs_summary_title)).toBeNull();
    fireEvent.click(button(dialog, "Ta bort two.wav"));
    await act(async () => finish(30));
    expect(FakeUpload.sent).toHaveLength(1);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await within(dialog).findByText(messages.flow_runs_summary_title);
  });

  it("keeps rejected edits to optional numbers and dates out of the review", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [
          { name: "antal", label: "Antal", type: "number", required: false },
          { name: "dag", label: "Dag", type: "date", required: false }
        ]
      })
    );
    const view = within(dialog);
    const number = view.getByLabelText(/^Antal/);
    const day = view.getByPlaceholderText("Välj ett datum");
    const edit = (field: HTMLElement, value: string) => {
      fireEvent.focus(field);
      fireEvent.change(field, { target: { value } });
      fireEvent.blur(field);
    };
    const next = button(dialog, messages.flow_runs_summary_next);
    edit(number, "12");
    edit(day, "2026-12-20");
    edit(number, "abc");
    edit(day, "2026-02-31");
    fireEvent.click(next);
    expect(view.queryByText(messages.flow_runs_summary_title)).toBeNull();
    expect(document.activeElement).toBe(number);
    edit(number, "9007199254740993");
    fireEvent.click(next);
    expect(document.activeElement).toBe(number);
    expect(view.getByText(messages.flow_runs_field_precision)).toBeTruthy();
    expect((number as HTMLInputElement).value).toBe("9007199254740993");
    edit(number, "0");
    fireEvent.click(next);
    expect(document.activeElement).toBe(day);
    edit(day, "");
    fireEvent.click(next);
    const summary = await view.findByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText("0")).toBeTruthy();
    expect(summary.textContent).not.toContain("2026");
  });

  it.each([
    { locale: "sv", copy: messages, invalid: "1.234,5", valid: "1,234", amount: 1.234 },
    { locale: "sv", copy: messages, invalid: " 3.4,5 ", valid: " 3,5 ", amount: 3.5 },
    { locale: "en", copy: en, invalid: "1,234", valid: "1.234", amount: 1.234 }
  ])(
    "keeps the decimal place when editing '$valid' in $locale",
    async ({ locale, copy, invalid, valid, amount }) => {
      const onStarted = vi.fn();
      api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
      api.routes[CONTRACT] = () => ({
        body: makeContract({
          form_fields: [{ name: "antal", label: "Antal", type: "number", required: true }]
        })
      });
      renderInApp(
        <IntlProvider locale={locale} messages={copy}>
          <Harness onStarted={onStarted} canEdit />
        </IntlProvider>
      );
      fireEvent.click(screen.getByRole("button", { name: "Kör" }));
      const input = await screen.findByLabelText(/^Antal/);
      const next = screen.getByRole("button", { name: copy.flow_runs_summary_next });
      fireEvent.change(input, { target: { value: invalid } });
      expect((input as HTMLInputElement).value).toBe(invalid);
      fireEvent.click(next);
      expect(document.activeElement).toBe(input);
      expect(input.getAttribute("aria-invalid")).toBe("true");
      fireEvent.change(input, { target: { value: valid } });
      expect((input as HTMLInputElement).value).toBe(valid);
      fireEvent.click(next);
      const summary = await screen.findByRole("region", { name: copy.flow_runs_summary_title });
      expect(within(summary).getByText(valid.trim())).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: copy.flow_runs_start_submit }));
      await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
      const start = api.stub.calls.find((call) => `${call.method} ${call.path}` === START);
      expect(start?.init.body).toMatchObject({ input_payload_json: { antal: amount } });
    }
  );

  it("fits the date picker to a narrow mouse window without undoing a rejected edit", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [{ name: "dag", label: "Dag", type: "date", required: false }]
      })
    );
    const view = within(dialog);
    const day = view.getByPlaceholderText("Välj ett datum");
    fireEvent.focus(day);
    fireEvent.change(day, { target: { value: "2026-02-" } });
    act(() => setViewport({ width: 320, height: 720, pointer: "fine" }));
    expect(view.getByPlaceholderText("Välj ett datum")).toBe(day);
    fireEvent.blur(day);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(document.activeElement).toBe(day);
    fireEvent.change(day, { target: { value: "2026-02-28" } });
    fireEvent.blur(day);
    const native = view.getByLabelText(/^Dag/) as HTMLInputElement;
    expect(native.type).toBe("date");
    expect(native.value).toBe("2026-02-28");
  });

  function rejectNativeDate(day: HTMLElement) {
    expect(day.getAttribute("type")).toBe("date");
    // jsdom does not implement editing a single segment of a native date.
    const validity = { badInput: true };
    Object.defineProperty(day, "validity", { value: validity });
    fireEvent.input(day);
    expect(day.getAttribute("aria-invalid")).toBe("true");
    return validity;
  }

  it("keeps only date rejections whose picker survives a publication change", async () => {
    setViewport("phone");
    api.routes[LIST] = () => ({ body: { items: [makeRunSummary()] } });
    const first = makeContract({
      form_fields: [
        { name: "start", label: "Start", type: "date", required: false },
        { name: "slut", label: "Slut", type: "date", required: false }
      ]
    });
    const { dialog, queryClient } = await openDialog(first);
    const view = within(dialog);
    const end = view.getByLabelText(/^Slut/);
    rejectNativeDate(view.getByLabelText(/^Start/));
    const validity = rejectNativeDate(end);

    api.routes[CONTRACT] = () => ({
      body: makeContract({
        published_flow_version: 4,
        form_fields: [
          { name: "start", label: "Plats", type: "text", required: true },
          { name: "slut", label: "Slut", type: "date", required: false }
        ]
      })
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    fireEvent.change(await view.findByLabelText(/^Plats/), { target: { value: "Uppsala" } });
    const next = button(dialog, messages.flow_runs_summary_next);
    fireEvent.click(next);
    expect(document.activeElement).toBe(end);
    expect(end.getAttribute("aria-invalid")).toBe("true");
    validity.badInput = false;
    fireEvent.blur(end);
    expect(button(dialog, messages.flow_run_more_reuse).getAttribute("aria-disabled")).not.toBe(
      "true"
    );
    fireEvent.click(next);
    const summary = await view.findByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText("Uppsala")).toBeTruthy();

    fireEvent.click(button(dialog, messages.back));
    api.routes[CONTRACT] = () => ({ body: { ...first, published_flow_version: 5 } });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const restored = await view.findByLabelText(/^Start/);
    expect(restored.getAttribute("aria-invalid")).not.toBe("true");
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByRole("region", { name: messages.flow_runs_summary_title });
  });

  it("keeps an incomplete native date distinct from a cleared optional date", async () => {
    setViewport("phone");
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [{ name: "dag", label: "Dag", type: "date", required: false }]
      })
    );
    const day = within(dialog).getByLabelText(/^Dag/);
    const validity = rejectNativeDate(day);
    const next = button(dialog, messages.flow_runs_summary_next);
    fireEvent.click(next);
    expect(document.activeElement).toBe(day);
    expect(day.getAttribute("aria-invalid")).toBe("true");
    validity.badInput = false;
    fireEvent.blur(day);
    fireEvent.click(next);
    await within(dialog).findByRole("region", { name: messages.flow_runs_summary_title });
  });

  const selectableSpeakers = {
    live: { available: false },
    speaker_labels: {
      default: true,
      selectable: true,
      required: false,
      unavailable_reason: null
    },
    max_speakers: { default: 6, form_field: null, participants_field: null }
  };

  it("blocks rejected speaker limits until corrected or speaker labels are switched off", async () => {
    const { dialog, onStarted } = await openDialog(
      makeContract({
        uses_flow_input: false,
        transcription: selectableSpeakers
      })
    );
    const view = within(dialog);
    const input = view.getByRole("spinbutton");
    const next = button(dialog, messages.flow_runs_summary_next);
    for (const value of ["0", "1.5"]) {
      fireEvent.focus(input);
      fireEvent.change(input, { target: { value } });
      fireEvent.blur(input);
      fireEvent.click(next);
      expect(document.activeElement).toBe(input);
      const messagesForInput = input
        .getAttribute("aria-describedby")
        ?.split(" ")
        .map((id) => document.getElementById(id)?.textContent);
      expect(
        messagesForInput?.filter((text) => text === messages.flow_runs_speaker_limit_invalid)
      ).toHaveLength(1);
      expect(view.queryByText(messages.flow_runs_summary_title)).toBeNull();
    }
    fireEvent.click(view.getByRole("checkbox"));
    fireEvent.click(next);
    await view.findByRole("region", { name: messages.flow_runs_summary_title });
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    const start = api.stub.calls.find((entry) => `${entry.method} ${entry.path}` === START);
    expect(start?.init.body).toMatchObject({ speaker_labels: false });
    expect(start?.init.body).not.toHaveProperty("max_speakers");
  });

  it("drops only the hidden speaker limit rejection when reusing answers", async () => {
    setViewport("phone");
    const source = makeRunSummary();
    api.routes[LIST] = () => ({ body: { items: [source] } });
    api.routes[DETAIL] = () => ({
      body: makeRunDetail({ ...source, input_payload_json: { dag: "2026-03-16" } })
    });
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [{ name: "dag", label: "Dag", type: "date", required: false }],
        transcription: selectableSpeakers
      })
    );
    const view = within(dialog);
    const reuse = await view.findByRole("button", { name: messages.flow_run_more_reuse });
    const labels = view.getByRole("checkbox");
    const rejectLimit = () => {
      const limit = view.getByRole("spinbutton");
      fireEvent.focus(limit);
      fireEvent.change(limit, { target: { value: "1.5" } });
      fireEvent.blur(limit);
      expect(reuse.getAttribute("aria-disabled")).toBe("true");
    };
    rejectLimit();
    // Astryx NumberInput reports onEntryErrorChange(null) when the switch unmounts it.
    fireEvent.click(labels);
    expect(view.queryByRole("spinbutton")).toBeNull();
    expect(reuse.getAttribute("aria-disabled")).not.toBe("true");
    fireEvent.click(labels);
    expect(view.getByRole("spinbutton").getAttribute("aria-invalid")).not.toBe("true");

    rejectLimit();
    const day = view.getByLabelText(/^Dag/) as HTMLInputElement;
    const validity = rejectNativeDate(day);
    fireEvent.click(labels);
    expect(reuse.getAttribute("aria-disabled")).toBe("true");
    validity.badInput = false;
    fireEvent.blur(day);
    expect(reuse.getAttribute("aria-disabled")).not.toBe("true");
    expect(day.value).toBe("");
    fireEvent.click(reuse);
    await waitFor(() => expect(day.value).toBe("2026-03-16"));
    expect(view.queryByRole("spinbutton")).toBeNull();
  });

  it("shows the inherited speaker limit without turning it into a run override", async () => {
    const { dialog, onStarted } = await openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({ input_format: "audio", accepted_mimetypes: ["audio/wav"] })
        ],
        transcription: selectableSpeakers
      })
    );
    pickFile(dialog, new File(["RIFF"], "möte.wav", { type: "audio/wav" }));
    await within(dialog).findByText(/Uppladdad/);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(await within(dialog).findByText("Ja, högst 6 talare")).toBeTruthy();
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    const start = api.stub.calls.find((entry) => `${entry.method} ${entry.path}` === START);
    expect(start?.init.body).not.toHaveProperty("max_speakers");
  });

  async function groupedAudio(maxFiles: number) {
    const opened = await openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({
            input_format: "audio",
            accepted_mimetypes: ["audio/wav"],
            max_files: maxFiles
          })
        ],
        transcription: {
          live: { available: false },
          single_recording: true,
          max_speakers: null,
          speaker_labels: {
            default: false,
            required: false,
            selectable: false,
            unavailable_reason: null
          }
        }
      })
    );
    const { dialog } = opened;
    const pick = (name: string) =>
      pickFile(dialog, new File(["RIFF"], name, { type: "audio/wav" }));
    pick("a.wav");
    pick("b.wav");
    const grouping = () => within(dialog).getByLabelText(messages.flow_runs_single_recording);
    await waitFor(() => expect(grouping()).toBeTruthy());
    fireEvent.click(grouping());
    return { ...opened, pick, grouping };
  }

  it("waits for all audio parts before grouping and clears the choice for a new selection", async () => {
    const { dialog, pick, grouping } = await groupedAudio(3);
    FakeUpload.hold = true;
    pick("c.wav");
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(3));
    expect(within(dialog).queryByLabelText(messages.flow_runs_single_recording)).toBeNull();
    act(() => FakeUpload.sent[2]!.finish());
    await waitFor(() => expect((grouping() as HTMLInputElement).checked).toBe(false));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(await within(dialog).findByText("3 separata inspelningar")).toBeTruthy();
  });

  it("groups only the selected audio parts, regardless of order or a refused extra file", async () => {
    const { dialog, onStarted, pick, grouping } = await groupedAudio(2);
    pick("extra.wav");
    fireEvent.click(await within(dialog).findByRole("button", { name: "Ta bort extra.wav" }));
    expect((grouping() as HTMLInputElement).checked).toBe(true);
    fireEvent.click(button(dialog, "Flytta upp b.wav, plats 2"));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(await within(dialog).findByText("En inspelning i 2 delar")).toBeTruthy();
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    const call = api.stub.calls.find((entry) => `${entry.method} ${entry.path}` === START);
    expect(call?.init.body).toMatchObject({
      step_inputs: { "step-1": { file_ids: ["file-2", "file-1"], single_recording: true } }
    });
  });

  function timedAudio(maxFiles: number) {
    return openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({
            input_format: "audio",
            accepted_mimetypes: ["audio/wav"],
            max_duration_seconds: 60,
            max_files: maxFiles
          })
        ]
      })
    );
  }

  it("checks the next clip when earlier pending selections are removed", async () => {
    const { dialog } = await timedAudio(2);
    const first = holdNextDuration();
    const second = holdNextDuration();
    const clips = ["one.wav", "two.wav", "three.wav"].map(
      (name) => new File(["a"], name, { type: "audio/wav" })
    );
    fireEvent.change(dialog.querySelector("input[type=file]")!, { target: { files: clips } });
    fireEvent.click(button(dialog, "Ta bort one.wav"));
    fireEvent.click(button(dialog, "Ta bort two.wav"));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(1));
    await act(async () => {
      first(10);
      second(10);
    });
    expect(FakeUpload.sent.map(({ body }) => body.get("upload_file"))).toEqual([clips[2]]);
  });

  it.each([30, 65])(
    "admits audio in picker order when the first duration check finishes last (%i seconds)",
    async (duration) => {
      const { dialog } = await timedAudio(2);
      const finish = holdNextDuration();
      const finishSecond = holdNextDuration();
      const clips = ["one.wav", "two.wav", "three.wav"].map(
        (name) => new File(["RIFF"], name, { type: "audio/wav" })
      );
      pickFile(dialog, ...clips);
      await act(async () => finishSecond(30));
      expect(FakeUpload.sent).toHaveLength(0);
      expect(within(dialog).queryByText(/Steget tar högst|Filer: 3 av 2/)).toBeNull();
      await act(async () => finish(duration));
      await within(dialog).findByText("Filer: 2 av 2");
      const overlong = duration > 60;
      const rejected = overlong ? "one.wav" : "three.wav";
      expect(within(dialog).getByText(overlong ? /one.wav är/ : /Steget tar högst/)).toBeTruthy();
      fireEvent.click(button(dialog, "Ta bort " + rejected));
      await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(2));
      expect(FakeUpload.sent).toHaveLength(2);
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      const summary = await within(dialog).findByRole("region", {
        name: messages.flow_runs_summary_title
      });
      expect(
        within(summary)
          .getAllByText(/\.wav$/)
          .map((item) => item.textContent)
      ).toEqual(overlong ? ["two.wav", "three.wav"] : ["one.wav", "two.wav"]);
    }
  );

  it("releases a place immediately when a pending audio file is removed between picks", async () => {
    const { dialog } = await timedAudio(2);
    const wav = (name: string) => new File(["RIFF"], name, { type: "audio/wav" });
    const finish = holdNextDuration();
    pickFile(dialog, wav("one.wav"), wav("two.wav"));
    await waitFor(() =>
      expect(within(dialog).getAllByText(messages.flow_runs_checking_audio)).toHaveLength(2)
    );
    const next = wav("three.wav");
    pickFile(dialog, next);
    fireEvent.click(button(dialog, "Ta bort one.wav"));
    await waitFor(() => expect(FakeUpload.sent[1]?.body.get("upload_file")).toBe(next));
    await act(async () => finish(30));
    expect(FakeUpload.sent).toHaveLength(2);
    expect(within(dialog).queryByText("one.wav")).toBeNull();
  });

  it.each(["accepted", "overlong", "removed"])(
    "keeps retry available after a competing clip leaves a two-file step (%s)",
    async (outcome) => {
      const { dialog } = await timedAudio(2);
      const wav = (name: string) => new File(["RIFF"], name, { type: "audio/wav" });
      pickFile(dialog, wav("one.wav"));
      await within(dialog).findByText(/Uppladdad/);
      const original = wav("two.wav");
      FakeUpload.hold = true;
      pickFile(dialog, original);
      await waitFor(() => expect(FakeUpload.sent).toHaveLength(2));
      act(() => FakeUpload.sent[1]!.fail());
      FakeUpload.hold = false;
      const name = messages.flow_transcript_upload_retry.replace("{name}", original.name);
      const retry = await within(dialog).findByRole("button", { name });
      const finish = holdNextDuration();
      pickFile(dialog, wav("extra.wav"));
      fireEvent.click(retry);
      act(() => {
        window.dispatchEvent(new Event("online"));
      });
      expect(FakeUpload.sent).toHaveLength(2);
      expect(
        within(dialog)
          .getByRole("button", { name, description: messages.flow_runs_retry_checking })
          .getAttribute("aria-disabled")
      ).toBe("true");
      if (outcome === "removed") fireEvent.click(button(dialog, "Ta bort extra.wav"));
      await act(async () => finish(outcome === "overlong" ? 65 : 30));
      if (outcome === "accepted") {
        await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(2));
        expect(
          within(dialog)
            .getByRole("button", { name, description: messages.flow_runs_retry_full })
            .getAttribute("aria-disabled")
        ).toBe("true");
      } else {
        expect(button(dialog, name).getAttribute("aria-disabled")).not.toBe("true");
      }
      if (outcome !== "removed") fireEvent.click(button(dialog, "Ta bort extra.wav"));
      fireEvent.click(button(dialog, name));
      await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(2));
      expect(FakeUpload.sent).toHaveLength(outcome === "accepted" ? 4 : 3);
      expect(FakeUpload.sent.at(-1)?.body.get("upload_file")).toBe(original);
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      const summary = await within(dialog).findByRole("region", {
        name: messages.flow_runs_summary_title
      });
      expect(within(summary).getByText("two.wav")).toBeTruthy();
    }
  );

  it("supersedes a pending check and keeps the original until the new upload succeeds", async () => {
    const { dialog } = await timedAudio(1);
    const pick = (name: string) => pickFile(dialog, new File(["a"], name, { type: "audio/wav" }));
    pick("one.wav");
    await within(dialog).findByText(/Uppladdad/);
    const finish = holdNextDuration();
    pick("two.wav");
    FakeUpload.hold = true;
    vi.mocked(measureAudioSeconds).mockResolvedValueOnce(null);
    pick("three.wav");
    await act(async () => finish(10));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(2));
    expect((FakeUpload.sent[1]!.body.get("upload_file") as File).name).toBe("three.wav");
    expect(within(dialog).queryByText("two.wav")).toBeNull();
    act(() => FakeUpload.sent[1]!.fail());
    const retry = messages.flow_transcript_upload_retry.replace("{name}", "three.wav");
    const button = await within(dialog).findByRole("button", { name: retry });
    expect(within(dialog).getByText("one.wav")).toBeTruthy();
    FakeUpload.hold = false;
    fireEvent.click(button);
    await waitFor(() => expect(within(dialog).queryByText("one.wav")).toBeNull());
    expect(within(dialog).getByText("three.wav")).toBeTruthy();
  });

  it.each(["before", "during"])(
    "keeps a retryable audio upload that failed %s the replacement check",
    async (when) => {
      const { dialog } = await timedAudio(1);
      FakeUpload.hold = true;
      const original = new File(["a"], "one.wav", { type: "audio/wav" });
      pickFile(dialog, original);
      await waitFor(() => expect(FakeUpload.sent).toHaveLength(1));
      const retry = messages.flow_transcript_upload_retry.replace("{name}", original.name);
      async function fail() {
        act(() => FakeUpload.sent[0]!.fail());
        await within(dialog).findByRole("button", { name: retry });
      }
      if (when === "before") await fail();
      const finish = holdNextDuration();
      pickFile(dialog, new File(["b"], "two.wav", { type: "audio/wav" }));
      if (when === "during") await fail();
      FakeUpload.hold = false;
      fireEvent.click(button(dialog, retry));
      await waitFor(() => expect(FakeUpload.sent[1]?.body.get("upload_file")).toBe(original));
      await act(async () => finish(65));
      fireEvent.click(button(dialog, "Ta bort two.wav"));
      await within(dialog).findByText(/Uppladdad/);
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      const summary = await within(dialog).findByRole("region", {
        name: messages.flow_runs_summary_title
      });
      expect(within(summary).getByText("one.wav")).toBeTruthy();
    }
  );

  it.each([false, true])(
    "preserves the original recording when a replacement exceeds the time limit (upload in flight: %s)",
    async (inFlight) => {
      const { dialog } = await timedAudio(1);
      FakeUpload.hold = inFlight;
      pickFile(dialog, new File(["a"], "one.wav", { type: "audio/wav" }));
      await waitFor(() => expect(FakeUpload.sent).toHaveLength(1));
      if (!inFlight) await within(dialog).findByText(/Uppladdad/);
      vi.mocked(measureAudioSeconds).mockResolvedValueOnce(65);
      pickFile(dialog, new File(["b"], "two.wav", { type: "audio/wav" }));
      await within(dialog).findByText(/Dela upp ljudet/);
      expect(FakeUpload.sent).toHaveLength(1);
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      expect(within(dialog).queryByText(messages.flow_runs_summary_title)).toBeNull();
      fireEvent.click(button(dialog, "Ta bort two.wav"));
      if (inFlight) {
        act(() => FakeUpload.sent[0]!.finish());
        await within(dialog).findByText(/Uppladdad/);
      }
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      await within(dialog).findByText(messages.flow_runs_summary_title);
      const summary = within(dialog).getByRole("region", {
        name: messages.flow_runs_summary_title
      });
      expect(within(summary).getByText("one.wav")).toBeTruthy();
      expect(within(summary).queryByText("two.wav")).toBeNull();
    }
  );

  it("starts with pasted text and no attachment when the file field is optional", async () => {
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog(
      makeContract({
        form_fields: [
          { name: "underlag", label: "Underlag", type: "text", required: true, order: 1 }
        ],
        steps_requiring_input: [makeInput({ label: "Bilagor", required: false })]
      })
    );
    const text = "Yttrande om förslaget till ny detaljplan.";
    fireEvent.change(within(dialog).getByLabelText(/^Underlag/), { target: { value: text } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = await within(dialog).findByRole("region", {
      name: messages.flow_runs_summary_title
    });
    expect(within(summary).getByText(text)).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    const body = api.stub.calls.find((entry) => `${entry.method} ${entry.path}` === START)?.init
      .body;
    expect(body).toMatchObject({ input_payload_json: { underlag: text } });
    expect(body).not.toHaveProperty("step_inputs");
    expect(FakeUpload.sent).toHaveLength(0);
  });

  it("uploads the files, sums up what is sent and starts the run pinned to the published version", async () => {
    const run = makeRunSummary({ id: "run-9", status: "queued" });
    api.routes[START] = () => ({ status: 201, body: run });
    const { dialog, onStarted } = await openDialog();
    fireEvent.change(within(dialog).getByLabelText(/^Ärende/), { target: { value: "Bygglov" } });
    pickFile(dialog, new File(["%PDF"], "brev.pdf", { type: "application/pdf" }));
    expect(await within(dialog).findByText(/Uppladdad/)).toBeTruthy();
    expect(FakeUpload.sent[0]?.url).toBe("/api/v1/flows/flow-1/steps/step-1/runtime-files/");
    // The person sees which part of the dialog this is, and how many files the step has.
    expect(within(dialog).getByText(messages.flow_runs_start_part_input)).toBeTruthy();

    fireEvent.click(button(dialog, messages.flow_runs_summary_next));

    // Nothing is sent until the person has seen what will be.
    const heading = within(dialog).getByRole("heading", { name: messages.flow_runs_summary_title });
    expect(document.activeElement).toBe(heading);
    expect(within(dialog).getByText(messages.flow_runs_start_part_review)).toBeTruthy();
    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    const scrollArea = within(dialog).getByRole("region", {
      name: messages.flow_runs_start_part_review
    });
    expect(scrollArea.tabIndex).toBe(0);
    expect(scrollArea.contains(summary)).toBe(true);
    // What is sent is the content here: no notice stands before it.
    expect(within(summary).queryByText(messages.flow_runs_start_ready_title)).toBeNull();
    expect(within(summary).queryByText(NO_INPUT)).toBeNull();
    expect(within(summary).getByText("Ärende")).toBeTruthy();
    expect(within(summary).getByText("Bygglov")).toBeTruthy();
    expect(within(summary).getByText("Brevet")).toBeTruthy();
    expect(within(summary).getByText("brev.pdf")).toBeTruthy();
    // The optional field left empty carries no answer.
    expect(within(summary).queryByText("Prioritet")).toBeNull();
    // The form waits, hidden, with its files and recordings.
    expect(within(dialog).queryByRole("textbox", { name: /^Ärende/ })).toBeNull();
    expect(api.stub.calls.filter((call) => call.method === "POST")).toEqual([]);
    await expectNoAxeViolations(document.body);

    fireEvent.click(button(dialog, messages.flow_runs_start_submit));

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(run));
    const call = api.stub.calls.find((entry) => `${entry.method} ${entry.path}` === START);
    expect(call?.init.body).toEqual({
      expected_flow_version: 4,
      input_payload_json: { arende: "Bygglov", prio: null },
      step_inputs: { "step-1": { file_ids: ["file-1"] } }
    });
    expect(call?.init.params?.header?.["Idempotency-Key"]).toBeTruthy();
  });

  it("downloads a file already uploaded to the form through a link signed for its owner", async () => {
    api.routes["POST /api/v1/files/{id}/signed-url/"] = () => ({
      body: { url: "http://backend:8000/api/v1/files/file-1/download/?token=signed", expires_at: 0 }
    });
    const saved: string[] = [];
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      saved.push(`${this.getAttribute("href")} ${this.download}`);
    });
    const { dialog } = await openDialog();
    pickFile(dialog, new File(["%PDF"], "brev.pdf", { type: "application/pdf" }));
    expect(await within(dialog).findByText(/Uppladdad/)).toBeTruthy();

    fireEvent.click(button(dialog, "Ladda ner brev.pdf"));
    await waitFor(() =>
      expect(saved).toEqual(["/api/v1/files/file-1/download/?token=signed brev.pdf"])
    );
    expect(
      api.stub.calls.find((call) => call.path === "/api/v1/files/{id}/signed-url/")?.init
    ).toMatchObject({
      params: { path: { id: "file-1" } },
      body: { content_disposition: "attachment" }
    });
    click.mockRestore();
  });

  it.each([
    [
      "not_started",
      "Uppladdningen startade inte inom 30 s. Kontrollera anslutningen och försök igen."
    ],
    ["server_not_responding", "Filen skickades, men servern svarade inte inom 30 s. Försök igen."],
    ["stalled", "Uppladdningen stod stilla i 30 s. Kontrollera anslutningen och försök igen."]
  ])("says which upload timeout ran out: %s", async (reason, text) => {
    FakeUpload.hold = true;
    const { dialog } = await openDialog();
    pickFile(dialog, new File(["%PDF"], "brev.pdf", { type: "application/pdf" }));
    await waitFor(() => expect(timeouts.fire).not.toBeNull());
    act(() => timeouts.fire?.({ reason, timeoutMs: 30_000 }));

    expect(await within(dialog).findByText(text)).toBeTruthy();
    // A screen reader hears why, not only that it failed.
    await waitFor(() =>
      expect(document.querySelector('[data-astryx-live-region="polite"]')?.textContent).toContain(
        `${messages.flow_runs_upload_failed.replace("{name}", "brev.pdf")} ${text}`
      )
    );
    // It may pass: the file can be sent again.
    expect(
      button(dialog, messages.flow_transcript_upload_retry.replace("{name}", "brev.pdf"))
    ).toBeTruthy();
  });

  async function pendingReuse(withContract = contract, beforeRead?: (dialog: HTMLElement) => void) {
    const source = makeRunSummary({ id: "run-7", flow_version: 4 });
    api.routes[LIST] = () => ({ body: { items: [source] } });
    const read = Promise.withResolvers<runsApi.RunDetail>();
    const spy = vi.spyOn(runsApi, "getRunForReuse").mockReturnValueOnce(read.promise);
    onTestFinished(() => spy.mockRestore());
    const opened = await openDialog(withContract);
    const reuse = await within(opened.dialog).findByRole("button", {
      name: messages.flow_run_more_reuse
    });
    beforeRead?.(opened.dialog);
    fireEvent.click(reuse);
    await waitFor(() => expect(spy).toHaveBeenCalledOnce());
    return {
      ...opened,
      reuse,
      signal: spy.mock.calls[0]![2],
      fail: () =>
        act(async () => {
          read.reject(new Error("Late failure"));
        }),
      finish: () =>
        act(async () => {
          read.resolve(makeRunDetail({ ...source, input_payload_json: { arende: "Bygglov" } }));
        })
    };
  }

  it("filters a long checklist without losing earlier picks and clears it on request", async () => {
    const options = ["Norr", "Söder", "Öst", "Väst", "A", "B", "C", "D", "Norr, öst"];
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [
          { name: "val", label: "Område", type: "multiselect", required: true, options }
        ]
      })
    );
    fireEvent.click(within(dialog).getByText(messages.flow_runs_field_choose_many));
    const search = await screen.findByPlaceholderText(messages.flow_runs_field_search);
    fireEvent.click(await screen.findByRole("option", { name: "Söder" }));
    fireEvent.change(search, { target: { value: "Norr," } });
    fireEvent.click(await screen.findByRole("option", { name: "Norr, öst" }));
    fireEvent.keyDown(search, { key: "Escape" });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText("Norr, öst")).toBeTruthy();
    expect(within(summary).getByText("Söder")).toBeTruthy();
    fireEvent.click(button(dialog, messages.back));
    fireEvent.click(within(dialog).getByRole("button", { name: /Rensa alla/ }));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(within(dialog).getByText(messages.flow_runs_field_choose_at_least_one)).toBeTruthy();
  });

  it("focuses the invalid choice when field names differ only by a Swedish letter", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [
          { name: "år", label: "År", type: "text", order: 1 },
          {
            name: "är",
            label: "Område",
            type: "select",
            required: true,
            options: ["Norr", "Söder"],
            order: 2
          }
        ]
      })
    );
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(document.activeElement).toBe(within(dialog).getByRole("combobox", { name: /Område/ }));
  });

  it("names the invalid field in a focused alert when the picker cannot receive focus", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [
          {
            name: "plats",
            label: "Område",
            type: "select",
            required: true,
            options: ["Norr", "Söder"]
          }
        ]
      })
    );
    const picker = within(dialog).getByRole("combobox", { name: /Område/ });
    vi.spyOn(picker, "focus").mockImplementation(() => {});
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(document.activeElement?.textContent).toContain("Område");
    expect(document.activeElement?.textContent).toContain(messages.flow_runs_field_required_choose);
    expect(document.activeElement?.querySelector('[role="alert"]')).toBeTruthy();
    expect(
      within(dialog).queryByRole("region", { name: messages.flow_runs_summary_title })
    ).toBeNull();
  });

  it("blocks review when a legacy required choice has no selectable option", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [
          { name: "val", label: "Område", type: "multiselect", required: true, options: [] }
        ]
      })
    );
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(
      within(dialog).queryByRole("region", { name: messages.flow_runs_summary_title })
    ).toBeNull();
    expect(document.activeElement?.textContent).toContain("Område");
    expect(within(dialog).getByText(/saknar alternativ/)).toBeTruthy();
  });

  it("withdraws only the retired choices and reviews the remaining selection before sending", async () => {
    const choices = (options: string[], version: number) =>
      makeContract({
        published_flow_version: version,
        form_fields: [
          { name: "val", label: "Område", type: "multiselect", required: true, options }
        ]
      });
    const { dialog, queryClient } = await openDialog(choices(["Syd", "Norr, öst", "Väst"], 4));
    for (const name of ["Syd", "Norr, öst", "Väst"]) {
      fireEvent.click(within(dialog).getByRole("checkbox", { name }));
    }
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    api.routes[CONTRACT] = () => ({ body: choices(["Norr, öst", "Väst"], 5) });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await within(dialog).findByText(messages.flow_runs_selection_changed);
    expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
    expect(within(dialog).getByDisplayValue("Syd")).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText("Norr, öst")).toBeTruthy();
    expect(within(summary).getByText("Väst")).toBeTruthy();
    api.routes[START] = () => ({ status: 201, body: makeRunSummary() });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() =>
      expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toMatchObject({
        expected_flow_version: 5,
        input_payload_json: { val: ["Norr, öst", "Väst"] }
      })
    );
  });

  it("ignores a late reply even if the person typed and then cleared their answer", async () => {
    const { dialog, finish } = await pendingReuse();
    const field = within(dialog).getByLabelText(/^Ärende/) as HTMLInputElement;
    fireEvent.change(field, { target: { value: "Eget ärende" } });
    fireEvent.change(field, { target: { value: "" } });
    await finish();
    expect(field.value).toBe("");
    expect(within(dialog).getByText(messages.flow_run_more_reuse_interrupted)).toBeTruthy();
  });

  it.each(["10000000000000001", "0.10000000000000001", "1e-500"])(
    "skips %s when parsing would change the previous answer",
    async (digits) => {
      const source = makeRunSummary();
      api.routes[LIST] = () => ({ body: { items: [source] } });
      // Supply raw digits so the fixture itself cannot round the answer.
      const raw = JSON.stringify(
        makeRunDetail({ ...source, input_payload_json: { antal: "raw" } })
      ).replace('"antal":"raw"', '"antal":' + digits);
      api.routes[DETAIL] = () => ({ body: raw });
      const { dialog } = await openDialog(
        makeContract({
          form_fields: [{ name: "antal", label: "Antal", type: "number", required: true }]
        })
      );
      const view = within(dialog);
      fireEvent.click(await view.findByRole("button", { name: messages.flow_run_more_reuse }));
      await view.findByText(
        `${messages.flow_run_more_reuse_none} ${messages.flow_run_more_reuse_skipped}`
      );
      expect((view.getByLabelText(/^Antal/) as HTMLInputElement).value).toBe("");
    }
  );

  it("skips an unsafe speaker count until speaker labels are switched off", async () => {
    const source = makeRunSummary({ flow_version: 3 });
    const antal = 10_000_000_000_000_000;
    api.routes[LIST] = () => ({ body: { items: [source] } });
    api.routes[DETAIL] = () => ({
      body: makeRunDetail({ ...source, input_payload_json: { antal } })
    });
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog(
      makeContract({
        published_flow_version: 4,
        form_fields: [{ name: "antal", label: "Antal", type: "number", required: true }],
        transcription: {
          live: { available: false },
          speaker_labels: {
            default: true,
            selectable: true,
            required: false,
            unavailable_reason: null
          },
          max_speakers: { default: 6, form_field: "antal", participants_field: null }
        }
      })
    );
    const view = within(dialog);
    const input = view.getByLabelText(/^Antal/) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "2" } });
    const reuse = await view.findByRole("button", { name: messages.flow_run_more_reuse });
    fireEvent.click(reuse);
    await view.findByText(
      `${messages.flow_run_more_reuse_none} ${messages.flow_run_more_reuse_skipped}`
    );
    expect(input.value).toBe("2");
    expect(screen.queryByRole("dialog", { name: /version 3/ })).toBeNull();

    fireEvent.click(view.getByRole("checkbox"));
    fireEvent.click(reuse);
    const preview = await screen.findByRole("dialog", { name: /version 3/ });
    expect(within(preview).getByText(String(antal))).toBeTruthy();
    fireEvent.click(button(preview, messages.flow_run_more_reuse_replace));
    await view.findByDisplayValue(String(antal));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByRole("region", { name: messages.flow_runs_summary_title });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    const start = api.stub.calls.find((call) => `${call.method} ${call.path}` === START);
    expect(start?.init.body).toMatchObject({
      speaker_labels: false,
      input_payload_json: { antal }
    });
  });

  it("reuses an exact large number and starts with the same numeric answer", async () => {
    const source = makeRunSummary();
    const antal = 10_000_000_000_000_000;
    api.routes[LIST] = () => ({ body: { items: [source] } });
    api.routes[DETAIL] = () => ({
      body: makeRunDetail({ ...source, input_payload_json: { antal } })
    });
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog(
      makeContract({
        form_fields: [{ name: "antal", label: "Antal", type: "number", required: true }]
      })
    );
    const view = within(dialog);
    fireEvent.click(await view.findByRole("button", { name: messages.flow_run_more_reuse }));
    await view.findByDisplayValue(String(antal));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = await view.findByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText(String(antal))).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    const start = api.stub.calls.find((call) => `${call.method} ${call.path}` === START);
    expect(start?.init.body).toMatchObject({ input_payload_json: { antal } });
  });

  it("shows previous answers in the same format as the final check", async () => {
    const text = "Första raden\nAndra raden";
    const source = makeRunSummary({ flow_version: 3 });
    api.routes[LIST] = () => ({ body: { items: [source] } });
    api.routes[DETAIL] = () => ({
      body: makeRunDetail({
        ...source,
        input_payload_json: { antal: 7.5, dag: "2026-11-12", val: ["A", "B"], text }
      })
    });
    const { dialog } = await openDialog(
      makeContract({
        published_flow_version: 4,
        requires_text_input: true,
        form_fields: [
          { name: "antal", label: "Antal", type: "number" },
          { name: "dag", label: "Dag", type: "date" },
          { name: "val", label: "Val", type: "multiselect", options: ["A", "B"] },
          { name: "kommentar", label: "Kommentar", type: "text" }
        ]
      })
    );
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Kommentar/), { target: { value: "Eget svar" } });
    fireEvent.click(await view.findByRole("button", { name: messages.flow_run_more_reuse }));
    const preview = await screen.findByRole("dialog", { name: /version 3/ });
    function expectAnswers(panel: HTMLElement) {
      const answers = within(panel);
      expect(answers.getByText("7,5")).toBeTruthy();
      expect(answers.getByText("12 november 2026")).toBeTruthy();
      expect(answers.getByText("Första raden Andra raden").textContent).toBe(text);
      const options = within(answers.getByRole("list")).getAllByRole("listitem");
      expect(options.map((option) => option.textContent)).toEqual(["A", "B"]);
    }
    expectAnswers(preview);
    expect(within(preview).getAllByText(messages.flow_run_more_reuse_new)).toHaveLength(4);
    const cleared = within(preview).getByText(messages.flow_run_more_reuse_clear);
    expect(within(cleared).getByText(messages.flow_run_more_reuse_after)).toBeTruthy();
    fireEvent.click(button(preview, messages.flow_run_more_reuse_replace));
    expect(view.queryByDisplayValue("Eget svar")).toBeNull();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expectAnswers(await view.findByRole("region", { name: messages.flow_runs_summary_title }));
  });

  it.each([3, 4])(
    "reuses my answers from version %i on demand, without old files",
    async (version) => {
      api.routes[LIST] = () => ({
        body: {
          count: 1,
          items: [makeRunSummary({ id: "run-7", flow_version: version })],
          has_more: true,
          status_counts: null
        }
      });
      api.routes[DETAIL] = () => ({
        body: makeRunDetail({
          id: "run-7",
          flow_version: version,
          input_payload_json: { arende: "Bygglov", prio: "Hög" }
        })
      });
      const { dialog } = await openDialog();
      const reuse = await within(dialog).findByRole("button", {
        name: messages.flow_run_more_reuse
      });
      expect(within(dialog).getByText(messages.flow_run_more_reuse_files)).toBeTruthy();
      const list = api.stub.calls.find((call) => `${call.method} ${call.path}` === LIST);
      expect((list?.init as { params?: { query?: unknown } }).params?.query).toEqual({
        limit: 1,
        mine: true,
        include_status_counts: false
      });
      // The run's input is a content read, made only when asked for.
      expect(api.stub.calls.some((call) => `${call.method} ${call.path}` === DETAIL)).toBe(false);

      const field = within(dialog).getByLabelText(/^Ärende/) as HTMLInputElement;
      fireEvent.click(reuse);
      if (version === 3) {
        const preview = await screen.findByRole("dialog", { name: /version 3/ });
        expect(within(preview).getByText(messages.flow_run_more_reuse_version)).toBeTruthy();
        expect(within(preview).getByText("Bygglov")).toBeTruthy();
        expect(field.value).toBe("");
        await expectNoAxeViolations(document.body);
        fireEvent.click(button(preview, messages.flow_run_more_reuse_apply));
      }

      await waitFor(() =>
        expect((within(dialog).getByLabelText(/^Ärende/) as HTMLInputElement).value).toBe("Bygglov")
      );
      expect(FakeUpload.sent).toEqual([]);
    }
  );

  it.each(["file", "version", "source", "close", "new read"])(
    "drops the old response after a change to the form (%s)",
    async (change) => {
      const { dialog, queryClient, finish, signal, reuse } = await pendingReuse();
      if (change === "file")
        pickFile(dialog, new File(["%PDF"], "brev.pdf", { type: "application/pdf" }));
      if (change === "version") {
        api.routes[CONTRACT] = () => ({ body: { ...contract, published_flow_version: 5 } });
        await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
      }
      if (change === "source") {
        api.routes[LIST] = () => ({ body: { items: [makeRunSummary({ id: "run-8" })] } });
        await act(() => queryClient.invalidateQueries({ queryKey: runKeys.list("flow-1") }));
      }
      if (change === "close") {
        fireEvent.click(button(dialog, messages.cancel));
        fireEvent.click(screen.getByRole("button", { name: "Kör" }));
        await screen.findByLabelText(/^Ärende/);
      }
      if (change === "new read") {
        api.routes[DETAIL] = () => ({
          body: makeRunDetail({
            id: "run-7",
            flow_version: 4,
            input_payload_json: { arende: "Senaste" }
          })
        });
        fireEvent.click(reuse);
        await screen.findByDisplayValue("Senaste");
      }
      await waitFor(() => expect(signal.aborted).toBe(true));
      await finish();
      expect(screen.queryByDisplayValue("Bygglov")).toBeNull();
      expect(screen.queryByRole("dialog", { name: /version/ })).toBeNull();
      if (change === "source" || change === "version")
        expect(within(dialog).getByText(messages.flow_run_more_reuse_updated)).toBeTruthy();
    }
  );

  it("keeps the submitted answers, review and Back in sync after a late response", async () => {
    const { dialog, finish } = await pendingReuse(
      { ...contract, steps_requiring_input: [] },
      (form) =>
        fireEvent.change(within(form).getByLabelText(/^Ärende/), { target: { value: "Mitt svar" } })
    );
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await finish();
    expect(within(dialog).getByText("Mitt svar", { selector: ":not(textarea)" })).toBeTruthy();
    fireEvent.click(button(dialog, messages.back));
    expect(within(dialog).getByDisplayValue("Mitt svar")).toBeTruthy();
    api.routes[START] = () => ({ status: 201, body: makeRunSummary() });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() =>
      expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toMatchObject({
        input_payload_json: { arende: "Mitt svar" }
      })
    );
  });

  it("abandons reuse at microphone reservation and leaves recording running", async () => {
    const spy = vi.spyOn(recorder, "RunRecorder").mockImplementation(function TestRecorder({
      handleRef,
      reserve,
      input
    }) {
      const [busy, setBusy] = useState(false);
      useImperativeHandle(handleRef, () => ({
        busy: () => busy,
        finishing: () => false,
        settled: async () => undefined,
        liveTranscriptFor: () => undefined
      }));
      return (
        <button
          type="button"
          onClick={() => {
            reserve(input.step_id, 1);
            setBusy(true);
          }}
        >
          {busy ? "Pågår" : "Spela in"}
        </button>
      );
    });
    onTestFinished(() => spy.mockRestore());
    const { dialog, finish, signal, reuse } = await pendingReuse({
      ...contract,
      steps_requiring_input: [
        makeInput({ input_format: "audio", accepted_mimetypes: ["audio/wav"] })
      ]
    });
    fireEvent.click(button(dialog, "Spela in"));
    expect(signal.aborted).toBe(true);
    await finish();
    expect(within(dialog).queryByDisplayValue("Bygglov")).toBeNull();
    fireEvent.click(reuse);
    expect(within(dialog).getByText(messages.flow_run_more_reuse_recording)).toBeTruthy();
    expect(button(dialog, "Pågår")).toBeTruthy();
  });

  it("preserves field errors if there is nothing to fill in", async () => {
    api.routes[LIST] = () => ({ body: { items: [makeRunSummary()] } });
    api.routes[DETAIL] = () => ({ body: makeRunDetail({ input_payload_json: {} }) });
    const { dialog } = await openDialog();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    fireEvent.click(
      await within(dialog).findByRole("button", { name: messages.flow_run_more_reuse })
    );
    expect(await within(dialog).findByText(messages.flow_run_more_reuse_none)).toBeTruthy();
    expect(within(dialog).getByText("Fyll i ”Ärende”.")).toBeTruthy();
  });

  it("suppresses late errors after the person changes the run name", async () => {
    const error = vi.spyOn(toast, "error");
    onTestFinished(() => error.mockRestore());
    const { dialog, fail } = await pendingReuse();
    fireEvent.change(within(dialog).getByLabelText(RUN_LABEL), { target: { value: "Egen" } });
    await fail();
    expect(error).not.toHaveBeenCalled();
  });

  it("asks once before replacing answers and retaining the current file and run name", async () => {
    const { dialog, finish, reuse } = await pendingReuse(contract, (form) => {
      fireEvent.change(within(form).getByLabelText(/^Ärende/), { target: { value: "Mitt svar" } });
      fireEvent.change(within(form).getByLabelText(RUN_LABEL), {
        target: { value: "Min körning" }
      });
      pickFile(form, new File(["%PDF"], "brev.pdf", { type: "application/pdf" }));
    });
    await finish();
    const preview = await screen.findByRole("dialog", { name: /version 4/ });
    expect(preview).toBe(dialog);
    const answers = within(preview).getAllByRole("definition");
    expect(answers.map((answer) => answer.textContent)).toEqual([
      messages.flow_run_more_reuse_current + "Mitt svar",
      messages.flow_run_more_reuse_after + "Bygglov"
    ]);
    expect(within(preview).queryByRole("textbox")).toBeNull();
    expect(within(preview).getByText(messages.flow_run_more_reuse_name_kept)).toBeTruthy();
    expect(within(preview).getByText(messages.flow_run_more_reuse_files_kept)).toBeTruthy();
    expect(button(preview, messages.flow_run_more_reuse_replace).getAttribute("type")).toBe(
      "button"
    );
    expect(document.activeElement).toBe(within(preview).getByRole("region", { name: /version 4/ }));
    fireEvent.submit(dialog.querySelector("form")!);
    expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
    fireEvent.click(button(preview, messages.flow_run_more_reuse_keep));
    expect(document.activeElement).toBe(reuse);
    expect(within(dialog).getByDisplayValue("Mitt svar")).toBeTruthy();
    api.routes[DETAIL] = () => ({
      body: makeRunDetail({
        id: "run-7",
        flow_version: 4,
        input_payload_json: { arende: "Bygglov" }
      })
    });
    fireEvent.click(reuse);
    fireEvent.click(
      await screen.findByRole("button", { name: messages.flow_run_more_reuse_replace })
    );
    expect(document.activeElement).toBe(reuse);
    expect(within(dialog).getByDisplayValue("Bygglov")).toBeTruthy();
    expect(within(dialog).getByDisplayValue("Min körning")).toBeTruthy();
    expect(within(dialog).getByText(/brev.pdf/)).toBeTruthy();
  });

  it("leaves the dialog dismissible if the contract is removed during a preview", async () => {
    const { dialog, finish, queryClient } = await pendingReuse(contract, (form) => {
      fireEvent.change(within(form).getByLabelText(/^Ärende/), { target: { value: "Eget" } });
    });
    await finish();
    await screen.findByRole("button", { name: messages.flow_run_more_reuse_replace });
    api.routes[CONTRACT] = () => ({ status: 503, body: { message: "Busy" } });
    await act(() => queryClient.resetQueries({ queryKey: runKeys.contract("flow-1") }));
    await within(dialog).findByText(messages.flow_runs_contract_failed);
    expect(screen.queryByRole("button", { name: messages.flow_run_more_reuse_replace })).toBeNull();
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("does not pass the second tap on Replace to a new footer action in its place", async () => {
    const { dialog, finish } = await pendingReuse(contract, (form) => {
      fireEvent.change(within(form).getByLabelText(/^Ärende/), { target: { value: "Eget" } });
    });
    await finish();
    const replace = button(dialog, messages.flow_run_more_reuse_replace);
    vi.spyOn(replace, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 400, 300, 44));
    const tap = { detail: 1, clientX: 120, clientY: 420 };
    fireEvent.click(replace, tap);
    expect(fireEvent.click(button(dialog, messages.cancel), tap)).toBe(false);
    expect(screen.queryByRole("alertdialog")).toBeNull();
    const next = button(dialog, messages.flow_runs_summary_next);
    expect(fireEvent.click(next, { ...tap, detail: 2 })).toBe(false);
    expect(fireEvent.click(next, { ...tap, clientY: 350 })).toBe(true);
    expect(within(dialog).getByText("Lägg till en fil i Brevet.")).toBeTruthy();
  });

  it.each(["escape", "source", "version", "refresh failed"])(
    "returns from a preview to the same draft without submitting (%s)",
    async (change) => {
      const { dialog, finish, reuse, queryClient } = await pendingReuse(contract, (form) => {
        fireEvent.change(within(form).getByLabelText(/^Ärende/), { target: { value: "Eget" } });
      });
      await finish();
      const replace = await screen.findByRole("button", {
        name: messages.flow_run_more_reuse_replace
      });
      replace.focus();
      if (change === "escape") fireEvent.keyDown(replace, { key: "Escape" });
      if (change === "source") {
        api.routes[LIST] = () => ({ body: { items: [] } });
        await act(() => queryClient.invalidateQueries({ queryKey: runKeys.list("flow-1") }));
      }
      if (change === "version") {
        api.routes[CONTRACT] = () => ({ body: { ...contract, published_flow_version: 5 } });
        await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
      }
      if (change === "refresh failed") {
        api.routes[CONTRACT] = () => ({ status: 503, body: { message: "Busy" } });
        await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
      }
      await waitFor(() => expect(replace.isConnected).toBe(false));
      const field = within(dialog).getByDisplayValue("Eget");
      if (change === "refresh failed") {
        expect(document.activeElement).toBe(
          within(dialog).getByRole("button", { name: /^Försök igen/ })
        );
      } else {
        expect(document.activeElement).toBe(change === "source" ? field : reuse);
      }
      expect(screen.getByRole("dialog")).toBe(dialog);
      expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
    }
  );

  it("says why the last run's input could not be read, with the error id for support", async () => {
    const error = vi.spyOn(toast, "error");
    onTestFinished(() => error.mockRestore());
    api.routes[LIST] = () => ({
      body: {
        count: 1,
        items: [makeRunSummary({ id: "run-7" })],
        has_more: true,
        status_counts: null
      }
    });
    api.routes[DETAIL] = () => ({
      status: 500,
      body: { message: "An unexpected error occurred.", error_id: "err-1" }
    });
    const { dialog } = await openDialog();
    fireEvent.click(
      await within(dialog).findByRole("button", { name: messages.flow_run_more_reuse })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(messages.flow_run_more_reuse_failed, {
        description: `${messages.error_occurred} · ${messages.error_id}: err-1`
      })
    );
  });

  it("does not offer the last run's input to a caller who has not run the flow", async () => {
    api.routes[LIST] = () => ({
      body: { count: 0, items: [], has_more: false, status_counts: {} }
    });
    const { dialog } = await openDialog();
    await waitFor(() =>
      expect(api.stub.calls.some((call) => `${call.method} ${call.path}` === LIST)).toBe(true)
    );
    expect(within(dialog).queryByRole("button", { name: messages.flow_run_more_reuse })).toBeNull();
  });

  it("goes back from the summary to the form as it was filled in", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [{ name: "arende", label: "Ärende", type: "text", required: false }]
      })
    );
    fireEvent.change(within(dialog).getByLabelText(/^Ärende/), { target: { value: "Bygglov" } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText("Bygglov")).toBeTruthy();

    fireEvent.click(button(dialog, messages.back));

    const field = within(dialog).getByLabelText(/^Ärende/) as HTMLInputElement;
    expect(field.value).toBe("Bygglov");
    expect(
      within(dialog).queryByRole("heading", { name: messages.flow_runs_summary_title })
    ).toBeNull();
    // Focus goes to the form's first control, the input.
    expect(document.activeElement).toBe(field);
    expect(button(dialog, messages.cancel)).toBeTruthy();
  });

  it("says when nothing is filled in, and the run can still start", async () => {
    const run = makeRunSummary({ id: "run-9", status: "queued" });
    api.routes[START] = () => ({ status: 201, body: run });
    const { dialog, onStarted } = await openDialog(
      makeContract({
        form_fields: [{ name: "arende", label: "Ärende", type: "text", required: false }]
      })
    );
    // A name for the run is no material for it.
    fireEvent.change(within(dialog).getByLabelText(RUN_LABEL), {
      target: { value: "Prov" }
    });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));

    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText(NO_INPUT)).toBeTruthy();
    expect(within(summary).queryByText(messages.flow_runs_start_ready_title)).toBeNull();
    expect(within(summary).getByText("Prov")).toBeTruthy();
    await expectNoAxeViolations(document.body);

    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(run));
  });

  describe("a flow whose fields are all optional and whose file is not", () => {
    const optionalFields = makeContract({
      form_fields: [
        { name: "motet", label: "Mötets namn", type: "text", required: false, order: 1 },
        { name: "datum", label: "Datum", type: "date", required: false, order: 2 }
      ],
      steps_requiring_input: [makeInput({ step_id: "step-1", label: "Brevet", required: true })]
    });

    it("opens with the file, and the fields follow", async () => {
      const { dialog } = await openDialog(optionalFields);
      const file = dialog.querySelector<HTMLInputElement>("input[type=file]")!;
      expect(before(file, within(dialog).getByLabelText(/^Mötets namn/))).toBe(true);
      expect(
        before(
          within(dialog).getByLabelText(/^Mötets namn/),
          within(dialog).getByLabelText(RUN_LABEL)
        )
      ).toBe(true);
    });

    it("omits a previous date that the current control cannot show", async () => {
      api.routes[LIST] = () => ({ body: { items: [makeRunSummary()] } });
      api.routes[DETAIL] = () => ({
        body: makeRunDetail({ input_payload_json: { datum: "i morgon" } })
      });
      const { dialog } = await openDialog(optionalFields);
      fireEvent.click(
        await within(dialog).findByRole("button", { name: messages.flow_run_more_reuse })
      );
      await within(dialog).findByText(
        `${messages.flow_run_more_reuse_none} ${messages.flow_run_more_reuse_skipped}`
      );
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      expect(
        within(dialog)
          .getByLabelText(/^Datum/)
          .getAttribute("aria-invalid")
      ).not.toBe("true");
    });

    it("keeps the first file problem actionable when an optional choice disappears", async () => {
      // A publication can remove an option the person selected before the refresh.
      const withOptions = (options: string[]) =>
        makeContract({
          ...optionalFields,
          form_fields: [{ name: "val", label: "Val", type: "multiselect", options }]
        });
      const { dialog, queryClient } = await openDialog(withOptions(["A", "B"]));
      fireEvent.click(within(dialog).getByRole("checkbox", { name: "A" }));
      api.routes[CONTRACT] = () => ({ body: { ...withOptions(["B"]), published_flow_version: 4 } });
      await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
      await waitFor(() => expect(within(dialog).queryByRole("checkbox", { name: "A" })).toBeNull());
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));

      expect(await within(dialog).findByText("Lägg till en fil i Brevet.")).toBeTruthy();
      expect(within(dialog).getByDisplayValue("A")).toBeTruthy();
      const files = dialog.querySelector('[id$="-input-step-1-files"]')!;
      expect(files.contains(document.activeElement)).toBe(true);
    });

    it("keeps the fields first when one of them must be filled in", async () => {
      const { dialog } = await openDialog();
      const file = dialog.querySelector<HTMLInputElement>("input[type=file]")!;
      expect(before(within(dialog).getByLabelText(/^Ärende/), file)).toBe(true);
    });
  });

  it("explains how to start a tool that needs JSON without offering a text-only start", async () => {
    const { dialog } = await openDialog(
      makeContract({ uses_flow_input: true, requires_json_input: true, tool_step_orders: [1] })
    );
    expect(within(dialog).getByText(messages.flow_runs_json_input_help)).toBeTruthy();
    expect(within(dialog).queryByText(messages.flow_runs_start_part_input)).toBeNull();
    expect(within(dialog).queryByText(messages.flow_runs_summary_next)).toBeNull();
    expect(dialog.querySelector("form, textarea, button[type=submit]")).toBeNull();
    await expectNoAxeViolations(document.body);
    fireEvent.click(within(dialog).getAllByRole("button", { name: messages.close }).at(-1)!);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
  });

  const structured = makeContract({
    published_flow_version: 4,
    requires_json_input: true,
    json_input_steps: [
      { step_order: 1, step_id: "step-1", in_request: true },
      { step_order: 2, step_id: "step-2", in_request: false }
    ]
  });

  const webJson = {
    ...structured,
    json_input: { keys: ["json"], max_bytes: 2048, requires_text: false }
  } satisfies RunContract;

  const namingField = {
    name: "arende",
    label: "Ärende",
    type: "text",
    required: true,
    order: 1
  } as const;
  const namingMetadata = { form_schema: { fields: [{ ...namingField, role: "run_label" }] } };

  it("reviews and sends shared answers once alongside separate JSON, text and step files", async () => {
    const { dialog, onStarted } = await openDialog({
      ...webJson,
      whole_input_in_request: true,
      form_fields: [{ ...namingField, role: "run_label" }],
      json_input: { ...webJson.json_input, requires_text: true },
      steps_requiring_input: [makeInput({ step_order: 3, step_id: "docs" })]
    });
    const view = within(dialog);
    expect(view.getByText(messages.flow_runs_whole_request_detail)).toBeTruthy();
    expect(view.getByText("Du behöver formulärsvar, JSON, text och dokument.")).toBeTruthy();
    expect(view.queryByLabelText(RUN_LABEL)).toBeNull();
    const next = button(dialog, messages.flow_runs_summary_next);
    const field = view.getByLabelText(/^Ärende/);
    const json = view.getByRole("textbox", { name: /Underlag som JSON/ });
    fireEvent.click(next);
    expect(document.activeElement).toBe(field);
    fireEvent.change(field, { target: { value: "A-12" } });
    fireEvent.change(view.getByLabelText(/^Text/), { target: { value: "Jämför" } });
    const files = dialog.querySelector<HTMLInputElement>('input[type=file]:not([accept*="json"])')!;
    fireEvent.change(files, {
      target: {
        files: ["a.pdf", "b.pdf"].map(
          (name) => new File(["%PDF"], name, { type: "application/pdf" })
        )
      }
    });
    await waitFor(() => expect(view.getAllByText(/Uppladdad/)).toHaveLength(2));
    fireEvent.click(button(dialog, "Flytta upp b.pdf, plats 2"));
    fireEvent.click(next);
    expect(document.activeElement).toBe(json);
    fireEvent.change(json, { target: { value: '{"arende":"B","text":0}' } });
    fireEvent.click(next);
    const review = within(view.getByRole("region", { name: messages.flow_runs_summary_title }));
    expect(review.getByText(messages.flow_runs_whole_request_detail)).toBeTruthy();
    expect(review.getAllByText("A-12")).toHaveLength(1);
    expect(review.getByText("Jämför")).toBeTruthy();
    expect(review.getByText("b.pdf")).toBeTruthy();
    expect(review.getByText(/Visa objekt/)).toBeTruthy();
    expect(review.getByText("Ingår i anrop från steg 1.")).toBeTruthy();
    await expectNoAxeViolations(document.body);
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 4,
      input_payload_json: { arende: "A-12", json: { arende: "B", text: 0 }, text: "Jämför" },
      step_inputs: { docs: { file_ids: ["file-2", "file-1"] } }
    });
  });

  const checkable = {
    ...webJson,
    form_fields: [namingField],
    json_input: { ...webJson.json_input, check_references: true }
  };
  const checkJson = "POST /api/v1/flows/{id}/run-contract/check-json/";

  it("checks only JSON and the version before review, then starts with all answers", async () => {
    const { dialog, onStarted } = await openDialog({
      ...checkable,
      json_input: { ...checkable.json_input, requires_text: true }
    });
    const view = within(dialog);
    const area = view.getByRole("textbox", { name: /Underlag som JSON/ });
    const next = button(dialog, messages.flow_runs_summary_next);
    const posts = () => api.stub.calls.filter((call) => call.method === "POST");
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    fireEvent.change(view.getByLabelText(/^Text/), { target: { value: "Förslag" } });
    fireEvent.change(area, { target: { value: "{" } });
    fireEvent.click(next);
    expect(posts()).toHaveLength(0);

    api.routes[checkJson] = () => ({
      status: 400,
      body: {
        message: "Missing input",
        code: "flow_input_required_field_missing",
        context: { field_name: "json" }
      }
    });
    fireEvent.change(area, { target: { value: '{"a":0}' } });
    expect(posts()).toHaveLength(0);
    fireEvent.click(next);
    await view.findByText(messages.flow_runs_json_error_missingValue);
    expect(document.activeElement).toBe(area);
    expect(view.getByDisplayValue("A-12")).toBeTruthy();
    expect(view.getByDisplayValue('{"a":0}')).toBe(area);
    expect(posts()[0]?.init.body).toEqual({
      expected_flow_version: 4,
      input_payload_json: { json: { a: 0 } }
    });
    expect(view.queryByText(messages.flow_runs_summary_title)).toBeNull();

    api.routes[checkJson] = () => ({ status: 204, body: undefined });
    fireEvent.change(area, { target: { value: '{"b":0}' } });
    fireEvent.click(next);
    await view.findByText(messages.flow_runs_summary_title);
    const start = button(dialog, messages.flow_runs_start_submit);
    // Both click counts occur on a second tap immediately after Review.
    expect(fireEvent.click(start, { detail: 2 })).toBe(false);
    expect(fireEvent.click(start, { detail: 1 })).toBe(false);
    expect(posts()).toHaveLength(2);
    expect(onStarted).not.toHaveBeenCalled();
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(start, { detail: 0 });
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(posts()[2]?.init.body).toEqual({
      expected_flow_version: 4,
      input_payload_json: { json: { b: 0 }, arende: "A-12", text: "Förslag" }
    });
  });

  it("never queues a run while offline and waits for a new start after reconnect", async () => {
    const { dialog, onStarted } = await openDialog(checkable);
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0]" }
    });
    api.routes[checkJson] = () => ({ status: 204, body: undefined });
    const create = vi.fn(() => ({ status: 201, body: makeRunSummary() }));
    api.routes[START] = create;
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByText(messages.flow_runs_summary_title);
    const start = view.getByRole<HTMLButtonElement>("button", {
      name: messages.flow_runs_start_submit
    });
    try {
      act(() => onlineManager.setOnline(false));
      fireEvent.submit(start.form!);
      expect(view.getByText(messages.flow_runs_start_offline)).toBeTruthy();
      expect(start.getAttribute("aria-disabled")).toBe("true");
    } finally {
      act(() => onlineManager.setOnline(true));
    }
    await waitFor(() => expect(start.getAttribute("aria-disabled")).not.toBe("true"));
    expect(create).not.toHaveBeenCalled();
    const response = Promise.withResolvers<void>();
    const post = api.stub.client.POST;
    const delayed = vi.spyOn(api.stub.client, "POST").mockImplementationOnce(async (...args) => {
      const result = post(...args);
      await response.promise;
      return result;
    });
    fireEvent.click(start);
    try {
      await waitFor(() => expect(create).toHaveBeenCalledOnce());
      act(() => onlineManager.setOnline(false));
      expect(view.queryByText(messages.flow_runs_start_offline)).toBeNull();
      expect(view.getByText(messages.flow_runs_start_awaiting_response)).toBeTruthy();
    } finally {
      delayed.mockRestore();
      act(() => onlineManager.setOnline(true));
      response.resolve();
    }
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(create).toHaveBeenCalledOnce();
  });

  it("keeps answers and shows one localized retry if the flow was unpublished", async () => {
    const { dialog } = await openDialog(checkable);
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0]" }
    });
    const unpublished = () => ({
      status: 400,
      body: { message: "Flow must be published.", code: "flow_not_published" }
    });
    api.routes[checkJson] = unpublished;
    api.routes[CONTRACT] = unpublished;
    const review = button(dialog, messages.flow_runs_summary_next);
    review.focus();
    fireEvent.click(review);
    await view.findByText(messages.flow_runs_not_published);
    expect(view.getByText(messages.flow_runs_unpublished_retry)).toBeTruthy();
    expect(view.queryByText("Flow must be published.")).toBeNull();
    expect(view.queryByText(messages.flow_runs_json_check_failed)).toBeNull();
    expect(button(dialog, messages.flow_runs_summary_next).getAttribute("aria-disabled")).toBe(
      "true"
    );
    api.routes[CONTRACT] = () => ({ body: { ...checkable, published_flow_version: 5 } });
    const retry = view.getByRole("button", { name: /^Försök igen/ });
    await waitFor(() => expect(document.activeElement).toBe(retry));
    fireEvent.click(retry);
    await view.findByText(messages.flow_runs_version_changed);
    expect(view.getByDisplayValue("[0]")).toBeTruthy();
    expect(view.getByDisplayValue("A-12")).toBeTruthy();
  });

  it("rechecks a changed publication without losing the JSON or starting a run", async () => {
    const { dialog } = await openDialog(checkable);
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0]" }
    });
    api.routes[CONTRACT] = () => ({ body: { ...checkable, published_flow_version: 5 } });
    api.routes[checkJson] = () => ({
      status: 400,
      body: { message: "Republished", code: "flow_run_stale_version" }
    });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByText(messages.flow_runs_version_changed);
    await waitFor(() =>
      expect(api.stub.calls.filter((c) => c.path.endsWith("/run-contract/"))).toHaveLength(2)
    );
    expect(view.getByDisplayValue("[0]")).toBeTruthy();
    expect(view.getByDisplayValue("A-12")).toBeTruthy();
    expect(view.queryByText(messages.flow_runs_summary_title)).toBeNull();
    api.routes[checkJson] = () => ({ status: 204, body: undefined });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByText(messages.flow_runs_summary_title);
    expect(api.stub.calls.filter((c) => c.method === "POST").map((c) => c.init.body)).toEqual([
      { expected_flow_version: 4, input_payload_json: { json: [0] } },
      { expected_flow_version: 5, input_payload_json: { json: [0] } }
    ]);
  });

  it.each(["Escape", "button"])("ignores late JSON results after %s", async (via) => {
    const { dialog, onStarted } = await openDialog(checkable);
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0]" }
    });
    api.routes[checkJson] = () => ({ status: 204, body: undefined });
    const review = button(dialog, messages.flow_runs_summary_next);
    fireEvent.click(review);
    const cancel = button(dialog, "Avbryt kontroll");
    expect(view.queryByRole("button", { name: messages.close })).toBeNull();
    cancel.focus();
    if (via === "Escape") fireEvent.keyDown(cancel, { key: "Escape" });
    else fireEvent.click(cancel);
    await act(async () => {});
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(document.activeElement).toBe(review);
    expect(button(dialog, messages.close)).toBeTruthy();
    expect(view.queryByText(messages.flow_runs_summary_title)).toBeNull();
    expect(view.getByDisplayValue("[0]")).toBeTruthy();
    expect(onStarted).not.toHaveBeenCalled();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByText(messages.flow_runs_summary_title);
  });

  it.each([429, 503])(
    "distinguishes an unavailable check (%i) from an unconfirmed start",
    async (status) => {
      const { dialog, onStarted } = await openDialog({ ...checkable, tool_step_orders: [2] });
      const view = within(dialog);
      fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
      fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
        target: { value: "[0]" }
      });
      api.routes[checkJson] = () => ({ status, body: { message: "Unavailable" } });
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      await view.findByText(messages.flow_runs_json_check_unavailable);
      expect(
        view.getByRole("button", {
          name: messages.flow_runs_start_with_tools,
          description: /Kontroll.*JSON.*Verktygsanrop i steg 2/i
        })
      ).toBeTruthy();
      expect(view.queryByText(messages.flow_runs_start_unconfirmed)).toBeNull();
      expect(onStarted).not.toHaveBeenCalled();
      fireEvent.click(button(dialog, messages.back));
      expect(view.getByDisplayValue("[0]")).toBeTruthy();
    }
  );

  it("returns to the JSON field without losing other answers when a nested value is missing", async () => {
    const { dialog } = await openDialog({ ...webJson, form_fields: [namingField] });
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    const area = view.getByRole("textbox", { name: /Underlag som JSON/ });
    fireEvent.change(area, { target: { value: '{"a":0}' } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    api.routes[START] = () => ({
      status: 400,
      body: {
        message: "Missing input",
        code: "flow_input_required_field_missing",
        context: { field_name: "json" }
      }
    });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await view.findByText(messages.flow_runs_json_error_missingValue);
    expect(document.activeElement).toBe(area);
    expect(view.getByDisplayValue("A-12")).toBeTruthy();
    expect(view.getByDisplayValue('{"a":0}')).toBe(area);
    fireEvent.change(area, { target: { value: '{"b":0}' } });
    expect(view.queryByText(messages.flow_runs_json_error_missingValue)).toBeNull();
  });

  it("keeps a loaded JSON value without a warning when the file picker is cancelled", async () => {
    const { dialog } = await openDialog(checkable);
    const view = within(dialog);
    const file = new File(["[1]"], "sample.json", { type: "application/json" });
    Object.defineProperty(file, "arrayBuffer", {
      value: async () => new TextEncoder().encode("[1]").buffer
    });
    pickFile(dialog, file);
    await view.findByDisplayValue("[1]");
    pickFile(dialog);
    expect(view.queryByText(messages.flow_runs_json_keep)).toBeNull();
    expect(view.getByDisplayValue("[1]")).toBeTruthy();
  });

  it.each(["invalid", "empty", "unreadable", "oversize", "wrong type"])(
    "blocks review after an %s replacement until the previous JSON is explicitly kept",
    async (reason) => {
      const { dialog } = await openDialog(checkable);
      const view = within(dialog);
      const area = view.getByRole("textbox", { name: /Underlag som JSON/ });
      fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
      fireEvent.change(area, { target: { value: "[1]" } });
      const file =
        reason === "wrong type"
          ? new File(["image"], "photo.png", { type: "image/png" })
          : new File(["{}"], "new.json", { type: "application/json" });
      const read = vi.fn(async () => {
        if (reason === "unreadable") throw new Error("Read failed");
        return new TextEncoder().encode(reason === "empty" ? " " : "{").buffer;
      });
      Object.defineProperty(file, "arrayBuffer", { value: read });
      if (reason === "oversize") {
        Object.defineProperty(file, "size", { value: MAX_JSON_SOURCE_BYTES + 1 });
      }
      pickFile(dialog, file);
      const notice = await view.findByText(/Det tidigare innehållet i ”Underlag som JSON”/);
      expect(read).toHaveBeenCalledTimes(reason === "oversize" || reason === "wrong type" ? 0 : 1);
      const next = button(dialog, messages.flow_runs_summary_next);
      fireEvent.click(next);
      expect(document.activeElement).toBe(notice);
      expect(view.getByDisplayValue("[1]")).toBe(area);
      expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
      fireEvent.click(button(dialog, messages.flow_runs_json_keep));
      expect(document.activeElement).toBe(area);
      expect(view.queryByText(/photo\.png/)).toBeNull();
      api.routes[checkJson] = () => ({ status: 204, body: undefined });
      fireEvent.click(next);
      await view.findByText(messages.flow_runs_summary_title);
      expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
        expected_flow_version: 4,
        input_payload_json: { json: [1] }
      });
    }
  );

  it("resolves failed replacements separately by editing and loading a new file", async () => {
    const { dialog } = await openDialog({
      ...checkable,
      json_input: { ...checkable.json_input, keys: ["json", "structured"] }
    });
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "A-12" } });
    const areas = view.getAllByRole("textbox", { name: /^JSON \(/ });
    function load(index: number, text: string) {
      const files = dialog.querySelectorAll('input[type="file"]');
      const file = new File([text], "new.json", { type: "application/json" });
      Object.defineProperty(file, "arrayBuffer", {
        value: async () => new TextEncoder().encode(text).buffer
      });
      fireEvent.change(files[index]!, { target: { files: [file] } });
    }
    for (const [index, area] of areas.entries()) {
      fireEvent.change(area, { target: { value: "[1]" } });
      load(index, "{");
    }
    await waitFor(() => expect(view.getAllByText(messages.flow_runs_json_keep)).toHaveLength(2));
    fireEvent.change(areas[0]!, { target: { value: "[2]" } });
    const next = button(dialog, messages.flow_runs_summary_next);
    fireEvent.click(next);
    const notice = view.getByText(/Det tidigare innehållet i ”JSON \(structured\)/);
    expect(document.activeElement).toBe(notice);
    expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
    load(1, "[3]");
    const confirm = await screen.findByRole("alertdialog", { description: /JSON \(structured\)/ });
    fireEvent.click(button(confirm, messages.flow_runs_json_replace));
    api.routes[checkJson] = () => ({ status: 204, body: undefined });
    fireEvent.click(next);
    await view.findByText(messages.flow_runs_summary_title);
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 4,
      input_payload_json: { json: [2], structured: [3] }
    });
  });

  it("asks before replacing edited JSON and ignores a file that finishes after typing", async () => {
    const { dialog } = await openDialog(webJson);
    const view = within(dialog);
    const area = view.getByRole<HTMLTextAreaElement>("textbox", { name: /Underlag som JSON/ });
    const load = (data: Promise<ArrayBuffer>) => {
      const file = new File(["[2]"], "new.json", { type: "application/json" });
      Object.defineProperty(file, "arrayBuffer", { value: () => data });
      pickFile(dialog, file);
    };
    const encode = (text: string) => new TextEncoder().encode(text).buffer;
    fireEvent.change(area, { target: { value: "[1]" } });
    load(Promise.resolve(encode('{"id":1,"id":2}')));
    await view.findByText(messages.flow_runs_json_error_duplicate);
    expect(area.value).toBe("[1]");
    const late = Promise.withResolvers<ArrayBuffer>();
    load(late.promise);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(view.getByText(messages.flow_runs_json_reading)).toBeTruthy();
    fireEvent.change(area, { target: { value: "[3]" } });
    await act(async () => late.resolve(encode("[2]")));
    expect(area.value).toBe("[3]");
    expect(view.queryByText(messages.flow_runs_json_reading)).toBeNull();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    load(Promise.resolve(encode("[4]")));
    const confirm = await screen.findByRole("alertdialog");
    expect(area.value).toBe("[3]");
    fireEvent.click(button(confirm, messages.flow_runs_json_replace));
    expect(area.value).toBe("[4]");
    expect(FakeUpload.sent).toHaveLength(0);
  });

  it("can retry a file when a new version raises the step's file limit", async () => {
    const first = {
      ...webJson,
      steps_requiring_input: [makeInput({ max_files: 2 })]
    };
    const { dialog, queryClient } = await openDialog(first);
    const input = dialog.querySelector<HTMLInputElement>('input[type=file]:not([accept*="json"])')!;
    const pdf = (name: string) => new File(["%PDF"], name, { type: "application/pdf" });
    FakeUpload.hold = true;
    const original = pdf("original.pdf");
    fireEvent.change(input, { target: { files: [original] } });
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(1));
    act(() => FakeUpload.sent[0]!.fail());
    FakeUpload.hold = false;
    const retry = messages.flow_transcript_upload_retry.replace("{name}", original.name);
    await within(dialog).findByRole("button", { name: retry });
    fireEvent.change(input, { target: { files: [pdf("a.pdf"), pdf("b.pdf")] } });
    await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(2));
    expect(button(dialog, retry).getAttribute("aria-disabled")).toBe("true");
    api.routes[CONTRACT] = () => ({
      body: {
        ...first,
        published_flow_version: 5,
        steps_requiring_input: [makeInput({ max_files: 3 })]
      }
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    await waitFor(() =>
      expect(button(dialog, retry).getAttribute("aria-disabled")).not.toBe("true")
    );
    fireEvent.click(button(dialog, retry));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(4));
    expect(FakeUpload.sent.at(-1)?.body.get("upload_file")).toBe(original);
  });

  it("keeps other answers when an unanswered field named constructor is removed", async () => {
    const { dialog, queryClient } = await openDialog({
      ...webJson,
      form_fields: [{ ...namingField, name: "constructor", required: false }]
    });
    const view = within(dialog);
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0]" }
    });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    await view.findByText(messages.flow_runs_summary_title);
    fireEvent.click(button(dialog, messages.back));
    api.routes[CONTRACT] = () => ({ body: { ...webJson, published_flow_version: 5 } });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    await waitFor(() => expect(view.queryByLabelText(/^Ärende/)).toBeNull());
    expect(view.getByDisplayValue("[0]")).toBeTruthy();
  });

  it("keeps compatible answers and separates a repurposed field on a mixed form", async () => {
    const announcements = recordAnnouncements();
    const { dialog, queryClient, onStarted } = await openDialog({
      ...webJson,
      form_fields: [namingField]
    });
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "Gammalt svar" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0]" }
    });
    api.routes[CONTRACT] = () => ({
      body: {
        ...webJson,
        published_flow_version: 5,
        form_fields: [{ ...namingField, label: "Mottagare" }]
      }
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const target = await view.findByLabelText<HTMLTextAreaElement>(/^Mottagare/);
    expect(
      within(dialog.querySelector("form")!).getByText(messages.flow_runs_version_changed)
    ).toBeTruthy();
    await waitFor(() => expect(announcements).toContain(messages.flow_runs_version_changed));
    expect(target.value).toBe("");
    expect(view.getByDisplayValue<HTMLTextAreaElement>("Gammalt svar").readOnly).toBe(true);
    fireEvent.change(target, { target: { value: "Nytt svar" } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 5,
      input_payload_json: { arende: "Nytt svar", json: [0] }
    });
  });

  it("uses a matching name field from metadata only on servers without roles", async () => {
    const { dialog, queryClient } = await openDialog(contract, namingMetadata);
    expect(within(dialog).queryByLabelText(RUN_LABEL)).toBeNull();
    api.routes[CONTRACT] = () => ({
      body: makeContract({ form_fields: [{ ...namingField, role: null }] })
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    expect(await within(dialog).findByLabelText(RUN_LABEL)).toBeTruthy();
  });

  it("lets a runner name a JSON run after its naming field was withdrawn", async () => {
    const { dialog, queryClient, onStarted } = await openDialog(
      makeContract({ form_fields: [{ ...namingField, role: "run_label" }] }),
      namingMetadata
    );
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: "Tidigare svar" } });
    api.routes[CONTRACT] = () => ({ body: { ...webJson, published_flow_version: 5 } });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const name = await view.findByLabelText<HTMLInputElement>(RUN_LABEL);
    expect(name.value).toBe("");
    expect((view.getByDisplayValue("Tidigare svar") as HTMLTextAreaElement).readOnly).toBe(true);
    fireEvent.change(name, { target: { value: "Rapport för maj" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[7]" }
    });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(view.getByText("Rapport för maj")).toBeTruthy();
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 5,
      input_payload_json: { json: [7] },
      run_label: "Rapport för maj"
    });
  });

  it("never overrides a published naming field with a previous standalone name", async () => {
    const { dialog, queryClient, onStarted } = await openDialog(webJson);
    const view = within(dialog);
    fireEvent.change(view.getByLabelText(RUN_LABEL), { target: { value: "Tidigare namn" } });
    api.routes[CONTRACT] = () => ({
      body: makeContract({
        published_flow_version: 5,
        form_fields: [{ ...namingField, role: "run_label" }]
      })
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const field = await view.findByLabelText(/^Ärende/);
    expect(view.queryByLabelText(RUN_LABEL)).toBeNull();
    expect((view.getByDisplayValue("Tidigare namn") as HTMLTextAreaElement).readOnly).toBe(true);
    fireEvent.change(field, { target: { value: "Nytt namn" } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(
      view.getByRole("region", { name: messages.flow_runs_summary_title }).textContent
    ).not.toContain("Tidigare namn");
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 5,
      input_payload_json: { arende: "Nytt namn" }
    });
  });

  it("checks input before review and sends one nested value without giving a runner step details", async () => {
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog(webJson, null, undefined, false);
    const view = within(dialog);
    expect(view.queryByText(messages.flow_runs_json_steps)).toBeNull();
    const area = view.getByRole("textbox", { name: /Underlag som JSON/ });
    const next = button(dialog, messages.flow_runs_summary_next);
    fireEvent.change(area, { target: { value: "42" } });
    fireEvent.click(next);
    expect(document.activeElement).toBe(area);
    expect(view.getByText(messages.flow_runs_json_error_shape)).toBeTruthy();
    const data = {
      count: 0,
      active: false,
      group: [null, "Ö"],
      text: "nested",
      step_inputs: ["ignored"]
    };
    fireEvent.change(area, { target: { value: JSON.stringify(data) } });
    fireEvent.click(next);
    expect(view.queryByText(messages.flow_runs_start_no_input_title)).toBeNull();
    const details = view.getByRole("button", { name: /Visa objekt med/ });
    const summary = view.getByRole("region", { name: messages.flow_runs_summary_title });
    expect(summary.textContent).not.toContain("ignored");
    fireEvent.click(details);
    const preview = summary.querySelector("pre")!;
    expect(preview.textContent).toBe(JSON.stringify(data, null, 2));
    expect(within(preview).getByText('"count"')).toBeTruthy();
    expect(within(preview).getByText("false")).toBeTruthy();
    expect(api.stub.calls.every((call) => call.method === "GET")).toBe(true);
    fireEvent.click(button(dialog, messages.back));
    expect((area as HTMLTextAreaElement).value).toBe(JSON.stringify(data));
    fireEvent.click(next);
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 4,
      input_payload_json: { json: data }
    });
  });

  it("shortens a long preview at a whole character and leaves the submitted JSON intact", async () => {
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog({
      ...webJson,
      json_input: { ...webJson.json_input, max_bytes: 8192 }
    });
    const value = ["a".repeat(3997) + "📄", false, 0];
    fireEvent.change(within(dialog).getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: JSON.stringify(value) }
    });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const view = within(dialog);
    fireEvent.click(view.getByRole("button", { name: /Visa lista med/ }));
    expect(view.getByText(messages.flow_runs_json_short_preview)).toBeTruthy();
    expect(dialog.querySelector("pre")?.textContent).toBe('["' + "a".repeat(3997));
    fireEvent.click(button(dialog, messages.flow_runs_json_collapse));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toMatchObject({
      input_payload_json: { json: value }
    });
  });

  it("checks the UTF-8 limit against the unique list entries sent at start", async () => {
    const payload = { arende: "Å", platser: ["Ön", "Ängen"], json: [0], text: "Ö" };
    const limit = new TextEncoder().encode(JSON.stringify(payload)).length;
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog({
      ...webJson,
      form_fields: [namingField, { name: "platser", label: "Platser", type: "list", order: 2 }],
      json_input: { ...webJson.json_input, max_bytes: limit, requires_text: true }
    });
    const view = within(dialog);
    const field = view.getByLabelText(/^Ärende/);
    fireEvent.change(field, { target: { value: "Åa" } });
    fireEvent.change(view.getByLabelText(/^Platser/), { target: { value: "Ön\nÄngen\n Ön " } });
    fireEvent.change(view.getByLabelText(/^Text/), { target: { value: "Ö" } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[ 0 ]" }
    });
    const next = button(dialog, messages.flow_runs_summary_next);
    fireEvent.click(next);
    expect(document.activeElement?.contains(view.getByText(/Minska mängden text eller JSON/))).toBe(
      true
    );
    expect(view.queryByText(messages.flow_runs_start_submit)).toBeNull();
    fireEvent.change(field, { target: { value: "Å" } });
    fireEvent.click(next);
    expect(view.getByText(messages.flow_runs_summary_title)).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toMatchObject({
      input_payload_json: payload
    });
  });

  it("lets the server measure decimals and preserves the draft after a size refusal", async () => {
    // The server serializes each measurement as 1e-06. Even the bare array
    // uses more bytes in the browser than the entire server payload.
    const readings = Array(6).fill(0.000001);
    const raw = JSON.stringify(readings);
    const budget = '{"json":[1e-06,1e-06,1e-06,1e-06,1e-06,1e-06]}'.length;
    expect(raw.length).toBeGreaterThan(budget);
    const { dialog, onStarted } = await openDialog({
      ...webJson,
      json_input: { ...webJson.json_input, max_bytes: budget }
    });
    const area = within(dialog).getByRole("textbox", { name: /Underlag som JSON/ });
    const submit = (value: string) => {
      fireEvent.change(area, { target: { value } });
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    };
    api.routes[START] = () => ({
      status: 400,
      body: { code: "flow_run_input_payload_too_large", message: "Too large" }
    });
    const oversized = JSON.stringify([...readings, 1]);
    submit(oversized);
    const error = await within(dialog).findByText(/Minska mängden text eller JSON/);
    expect(document.activeElement?.contains(error)).toBe(true);
    expect((area as HTMLTextAreaElement).value).toBe(oversized);
    expect(onStarted).not.toHaveBeenCalled();

    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    submit(raw);
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    const posts = api.stub.calls.filter((call) => call.method === "POST");
    expect(posts).toHaveLength(2);
    expect(posts[1]?.init.body).toMatchObject({ input_payload_json: { json: readings } });
  });

  it("keeps both JSON sources and text distinct and confirms a tool call", async () => {
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, onStarted } = await openDialog({
      ...webJson,
      tool_step_orders: [1],
      json_input: { keys: ["json", "structured"], max_bytes: 4096, requires_text: true }
    });
    const view = within(dialog);
    const enter = (name: RegExp, value: string) =>
      fireEvent.change(view.getByRole("textbox", { name }), { target: { value } });
    const next = button(dialog, messages.flow_runs_summary_next);
    enter(/JSON \(json\)/, '{"rows":[3]}');
    fireEvent.click(next);
    const second = view.getByRole("textbox", { name: /JSON \(structured\)/ });
    expect(document.activeElement).toBe(second);
    enter(/JSON \(structured\)/, "[false,0]");
    fireEvent.click(next);
    expect(view.getByText(messages.flow_runs_free_text_required)).toBeTruthy();
    enter(/^Text/, "Sammanfatta");
    fireEvent.click(next);
    const review = within(view.getByRole("region", { name: messages.flow_runs_summary_title }));
    expect(review.getByText(messages.flow_runs_fixed_tool_info)).toBeTruthy();
    expect(review.getByText(messages.flow_runs_json_steps_either)).toBeTruthy();
    expect(review.getByText("Används i steg 1 och 2.")).toBeTruthy();
    expect(review.getByText("Ingår i anrop från steg 1.")).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_start_with_tools));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toMatchObject({
      input_payload_json: { json: { rows: [3] }, structured: [false, 0], text: "Sammanfatta" }
    });
  });

  it("keeps a malformed first file editable and flags it before review", async () => {
    const { dialog } = await openDialog(webJson);
    const view = within(dialog);
    const text = '{"value":0,}';
    const file = new File([text], "input.json", { type: "application/json" });
    Object.defineProperty(file, "arrayBuffer", {
      value: async () => new TextEncoder().encode(text).buffer
    });
    pickFile(dialog, file);
    await view.findByText(messages.flow_runs_json_error_syntax);
    const area = view.getByDisplayValue(text);
    expect(area.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(area, { target: { value: '{"value":0}' } });
    expect(view.queryByText(messages.flow_runs_json_error_syntax)).toBeNull();
    expect(FakeUpload.sent).toHaveLength(0);
  });

  it("reads a JSON file into the editable field without uploading it", async () => {
    const { dialog } = await openDialog(webJson);
    const view = within(dialog);
    const data = " ".repeat(webJson.json_input.max_bytes) + '[{"station":"Ån"}]';
    const file = new File([data], "data.json", { type: "application/json" });
    Object.defineProperty(file, "arrayBuffer", {
      value: async () => new TextEncoder().encode(data).buffer
    });
    view.getByRole("button", { name: /Läs in JSON-fil för/ }).focus();
    pickFile(dialog, file);
    const area = view.getByRole("textbox", { name: /Underlag som JSON/ }) as HTMLTextAreaElement;
    await waitFor(() => expect(area.value).toBe(data));
    expect(document.activeElement).toBe(area);
    expect(api.stub.calls.every((call) => call.method === "GET")).toBe(true);
    expect(FakeUpload.sent).toHaveLength(0);
    fireEvent.click(button(dialog, messages.flow_runs_json_steps));
    expect(view.getByRole("button", { name: /Steg 1.*Anrop med JSON/ })).toBeTruthy();
    expect(view.queryByText(messages.flow_runs_json_input_title)).toBeNull();
    await expectNoAxeViolations(document.body);
  });

  it("keeps focus in the second JSON field when the first file finishes reading", async () => {
    const { dialog } = await openDialog({
      ...webJson,
      json_input: { ...webJson.json_input, keys: ["json", "structured"] }
    });
    const view = within(dialog);
    const read = Promise.withResolvers<ArrayBuffer>();
    const file = new File(["[7]"], "data.json", { type: "application/json" });
    Object.defineProperty(file, "arrayBuffer", { value: () => read.promise });
    view.getByRole("button", { name: /Läs in JSON-fil för.*\(json\)/ }).focus();
    pickFile(dialog, file);
    const second = view.getByRole("textbox", { name: /JSON \(structured\)/ });
    second.focus();
    read.resolve(new TextEncoder().encode("[7]").buffer);
    await view.findByDisplayValue("[7]");
    expect(document.activeElement).toBe(second);
  });

  it("keeps withdrawn JSON available to copy but does not send it under a new key", async () => {
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    const { dialog, queryClient, onStarted } = await openDialog(webJson);
    const view = within(dialog);
    const old = '{"station":"A"}';
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: old }
    });
    api.routes[CONTRACT] = () => ({
      body: {
        ...webJson,
        published_flow_version: 5,
        json_input: { ...webJson.json_input, keys: ["structured"] }
      }
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const prior = (await view.findByRole("textbox", {
      name: /Tidigare underlag/
    })) as HTMLTextAreaElement;
    await waitFor(() => expect(prior.readOnly).toBe(true));
    const input = view.getByRole("textbox", { name: /Underlag som JSON/ }) as HTMLTextAreaElement;
    expect(input.value).toBe("");
    fireEvent.change(input, { target: { value: '{"station":"B"}' } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
      expected_flow_version: 5,
      input_payload_json: { structured: { station: "B" } }
    });
  });

  it.each([
    ["text", makeContract({ uses_flow_input: true }), /^Text/],
    [
      "text with JSON",
      { ...webJson, json_input: { ...webJson.json_input, requires_text: true } },
      /^Text/
    ],
    ["a form answer", makeContract({ form_fields: contract.form_fields }), /^Ärende/]
  ] as const)(
    "keeps %s copyable but out of a republished JSON-only run",
    async (_, first, label) => {
      const { dialog, queryClient, onStarted } = await openDialog(first);
      const view = within(dialog);
      const draft = "  Kontrollera uppgifterna  ";
      const original = view.getByLabelText(label);
      original.focus();
      fireEvent.change(original, { target: { value: draft } });
      api.routes[CONTRACT] = () => ({ body: { ...webJson, published_flow_version: 5 } });
      await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));

      const previous = await view.findByRole<HTMLTextAreaElement>("textbox", {
        name: /Tidigare underlag.*inte skickas/
      });
      expect(document.activeElement).toBe(previous);
      expect(previous.readOnly).toBe(true);
      expect(previous.value).toBe(draft);
      fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
        target: { value: "[7]" }
      });
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      const review = view.getByRole("region", { name: messages.flow_runs_summary_title });
      expect(review.textContent).not.toContain(draft.trim());
      api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
      fireEvent.click(button(dialog, messages.flow_runs_start_submit));
      await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
      expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
        expected_flow_version: 5,
        input_payload_json: { json: [7] }
      });
    }
  );

  it("keeps the fallback for a legacy contract without a JSON specification", async () => {
    const { dialog } = await openDialog({ ...structured, form_fields: contract.form_fields });
    expect(within(dialog).getByText(messages.flow_runs_json_input_title)).toBeTruthy();
    expect(dialog.querySelector("form,textarea,button[type=submit]")).toBeNull();
  });

  it("lets an editor inspect the matching step without sending data or revealing its configuration", async () => {
    const { dialog } = await openDialog(structured, null, [
      makeStep(1, {
        user_description: "Hämta prognos",
        input_source: "tool",
        input_config: { tool: { arguments: { city: "{{flow_input.json.private}}" } } }
      }),
      makeStep(2, { user_description: "Sammanfatta" })
    ]);
    const view = within(dialog);
    const first = view.getByRole("button", { name: /Steg 1.*Anrop med JSON/ });
    const second = view.getByRole("button", { name: /Steg 2.*Läser JSON/ });
    expect(before(first, second)).toBe(true);
    first.focus();
    fireEvent.click(first);
    expect(view.getByText("Hämta prognos")).toBeTruthy();
    expect(document.activeElement).toBe(first);
    expect(view.getByRole("link").getAttribute("href")).toBe(
      "https://docs.eneo.ai/dev/sv/guides/flows-api-guide#get-the-run-contract"
    );
    expect(dialog.textContent).not.toContain("private");
    expect(dialog.querySelector("form, button[type=submit]")).toBeNull();
    expect(api.stub.calls.every((call) => call.method === "GET")).toBe(true);
    await expectNoAxeViolations(document.body);
  });

  it.each([
    ["reordered steps", structured, [makeStep(1, { id: "step-2" }), makeStep(2, { id: "step-1" })]],
    ["an older workspace", { ...structured, published_flow_version: 5 }, [makeStep(1), makeStep(2)]]
  ] as const)("keeps published numbers without attaching names from %s", async (_, data, steps) => {
    const { dialog } = await openDialog(data, null, [...steps]);
    expect(within(dialog).getByText(messages.flow_runs_json_changed)).toBeTruthy();
    expect(within(dialog).getByText(/Steg 2.*Läser JSON/)).toBeTruthy();
    expect(dialog.textContent).not.toContain("Steg nummer");
    expect(within(dialog).queryByRole("button", { name: /Steg/ })).toBeNull();
  });

  it("does not keep another step open when a new version reuses its position", () => {
    function guidance(version: number, id: string) {
      const flow = makeFlow({
        published_version: version,
        permissions: flowPermissions({ can_edit: true }),
        steps: [makeStep(1, { id })]
      });
      const contract = {
        ...structured,
        published_flow_version: version,
        json_input_steps: [{ step_order: 1, step_id: id, in_request: true }]
      };
      return <JsonInputGuidance flow={flow} contract={contract} current />;
    }

    const { rerender } = renderInApp(guidance(4, "step-a"));
    const first = () => screen.getByRole("button", { name: /Steg 1.*Anrop med JSON/ });
    fireEvent.click(first());
    expect(first().getAttribute("aria-expanded")).toBe("true");
    rerender(guidance(5, "step-b"));
    expect(first().getAttribute("aria-expanded")).toBe("false");
  });

  it("keeps an inspected step open and focused across a refresh of the same version", async () => {
    const { dialog, queryClient } = await openDialog(structured);
    const step = within(dialog).getByRole("button", { name: /Steg 1.*Anrop med JSON/ });
    step.focus();
    fireEvent.click(step);

    const refresh = Promise.withResolvers<RunContract>();
    const pending = queryClient.query({
      queryKey: runKeys.contract("flow-1"),
      queryFn: () => refresh.promise,
      staleTime: 0
    });
    try {
      await waitFor(() => expect(queryClient.isFetching()).toBe(1));
      expect(document.activeElement).toBe(step);
      expect(step.getAttribute("aria-expanded")).toBe("true");
    } finally {
      refresh.resolve({ ...structured });
      await act(() => pending.then(() => undefined));
    }
    await waitFor(() => expect(queryClient.isFetching()).toBe(0));
    expect(document.activeElement).toBe(step);
    expect(step.getAttribute("aria-expanded")).toBe("true");
  });

  it("hides stale details on refresh failure without referring the editor to the owner", async () => {
    const { dialog, queryClient } = await openDialog(structured);
    api.routes[CONTRACT] = () => ({ status: 503, body: { message: "Busy" } });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const view = within(dialog);
    expect(await view.findByText(messages.query_error_refresh_title)).toBeTruthy();
    expect(view.queryByText(messages.flow_runs_json_input_help)).toBeNull();
    expect(view.queryByRole("button", { name: /Steg 1/ })).toBeNull();
    expect(dialog.querySelector("button[type=submit]")).toBeNull();
  });

  it("withholds even cached inspection details without edit access", async () => {
    const { dialog } = await openDialog(structured, null, undefined, false);
    expect(within(dialog).getByText(messages.flow_runs_json_input_help)).toBeTruthy();
    expect(within(dialog).queryByRole("link")).toBeNull();
    expect(dialog.textContent).not.toContain("Steg");
  });

  it("keeps answers verbatim when a new version cannot be filled in here", async () => {
    const { dialog, queryClient } = await openDialog({
      ...webJson,
      form_fields: [namingField]
    });
    const view = within(dialog);
    const answer = "  Plats norr  ";
    fireEvent.change(view.getByLabelText(/^Ärende/), { target: { value: answer } });
    fireEvent.change(view.getByRole("textbox", { name: /Underlag som JSON/ }), {
      target: { value: "[0" }
    });
    api.routes[CONTRACT] = () => ({
      body: { ...structured, published_flow_version: 5, json_input: null }
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    await view.findByText(messages.flow_runs_json_input_title);
    for (const value of [answer, "[0"]) {
      const field = view.getByDisplayValue(value.trim()) as HTMLTextAreaElement;
      expect(field.readOnly).toBe(true);
      expect(field.value).toBe(value);
    }
    expect(dialog.querySelector("button[type=submit]")).toBeNull();
  });

  it("withdraws a stale start but still protects entered text when a new version requires JSON", async () => {
    const first = makeContract({ uses_flow_input: true });
    const { dialog, queryClient } = await openDialog(first);
    fireEvent.change(within(dialog).getByLabelText(/^Text/), { target: { value: "Bygglov" } });
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    button(dialog, messages.flow_runs_start_submit).focus();

    api.routes[CONTRACT] = () => ({
      body: { ...first, published_flow_version: 5, requires_json_input: true }
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    const notice = await within(dialog).findByText(messages.flow_runs_json_input_title);
    expect(document.activeElement?.contains(notice)).toBe(true);
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(within(dialog).queryByText(messages.flow_runs_start_submit)).toBeNull();
    expect(within(dialog).getByText(messages.flow_runs_previous_input)).toBeTruthy();
    expect(within(dialog).getByText("Bygglov")).toBeTruthy();
    expect(within(dialog).queryByText(messages.flow_runs_summary_title)).toBeNull();
    fireEvent.click(within(dialog).getAllByRole("button", { name: messages.close }).at(-1)!);
    expect(
      await screen.findByRole("alertdialog", { name: messages.flow_run_dialog_close_confirm_title })
    ).toBeTruthy();
    expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
  });

  it("is ready without input when the flow reads none", async () => {
    const { dialog } = await openDialog(makeContract({ uses_flow_input: false }));
    expect(dialog.querySelector("textarea")).toBeNull();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));

    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText(messages.flow_runs_start_ready_title)).toBeTruthy();
    expect(within(summary).queryByText(NO_INPUT)).toBeNull();
  });

  it("asks for the text before the summary when a step reads it", async () => {
    const { dialog } = await openDialog(makeContract({ uses_flow_input: true }), null, [
      makeStep(1, { input_source: "http_get" })
    ]);
    const text = within(dialog).getByLabelText(
      new RegExp(`^${messages.flow_runs_free_text}`)
    ) as HTMLTextAreaElement;
    expect(text.required || text.getAttribute("aria-required") === "true").toBe(true);

    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(await within(dialog).findByText(messages.flow_runs_free_text_required)).toBeTruthy();
    expect(
      within(dialog).queryByRole("region", { name: messages.flow_runs_summary_title })
    ).toBeNull();
    expect(document.activeElement).toBe(text);

    fireEvent.change(text, { target: { value: "Kommunstyrelsen beslutade i dag." } });
    expect(within(dialog).queryByText(messages.flow_runs_free_text_required)).toBeNull();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const summary = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(summary).getByText("Kommunstyrelsen beslutade i dag.")).toBeTruthy();
  });

  it("asks before closing a form with something filled in, and closes an empty one", async () => {
    const { dialog } = await openDialog();
    fireEvent.change(within(dialog).getByLabelText(/^Ärende/), { target: { value: "Bygglov" } });
    fireEvent.click(button(dialog, messages.cancel));

    const confirm = await screen.findByRole("alertdialog", {
      name: messages.flow_run_dialog_close_confirm_title
    });
    fireEvent.click(
      within(confirm).getByRole("button", { name: messages.flow_run_dialog_close_confirm_keep })
    );
    await waitFor(() =>
      expect(
        screen.queryByRole("alertdialog", { name: messages.flow_run_dialog_close_confirm_title })
      ).toBeNull()
    );
    expect((within(dialog).getByLabelText(/^Ärende/) as HTMLInputElement).value).toBe("Bygglov");

    fireEvent.click(button(dialog, messages.cancel));
    fireEvent.click(
      within(
        await screen.findByRole("alertdialog", {
          name: messages.flow_run_dialog_close_confirm_title
        })
      ).getByRole("button", { name: messages.flow_run_dialog_close_confirm_discard })
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Kör Medborgarbrev" })).toBeNull()
    );

    // Opened again, empty: nothing to lose, nothing to ask.
    fireEvent.click(screen.getByRole("button", { name: "Kör" }));
    const again = await screen.findByRole("dialog", { name: "Kör Medborgarbrev" });
    await within(again).findByLabelText(/^Ärende/);
    fireEvent.click(button(again, messages.cancel));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Kör Medborgarbrev" })).toBeNull()
    );
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("keeps the form and what was filled in when the contract cannot be read again", async () => {
    const { dialog, queryClient } = await openDialog();
    fireEvent.change(within(dialog).getByLabelText(/^Ärende/), { target: { value: "Bygglov" } });

    api.routes[CONTRACT] = () => ({ status: 503, body: { message: "Busy" } });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));

    expect(await within(dialog).findByText(messages.query_error_refresh_title)).toBeTruthy();
    expect((within(dialog).getByLabelText(/^Ärende/) as HTMLInputElement).value).toBe("Bygglov");
    expect(within(dialog).queryByText(messages.flow_runs_contract_failed)).toBeNull();
  });

  it.each(["input", "review"])(
    "resumes %s after retrying a failed contract refresh",
    async (part) => {
      const { dialog, queryClient, onStarted } = await openDialog(webJson);
      const view = within(dialog);
      const area = view.getByRole("textbox", { name: /Underlag som JSON/ });
      fireEvent.change(area, { target: { value: "[7]" } });
      if (part === "review") fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      const action =
        part === "review" ? messages.flow_runs_start_submit : messages.flow_runs_summary_next;

      api.routes[CONTRACT] = () => ({ status: 503, body: { message: "Busy" } });
      await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
      await view.findByText(messages.query_error_refresh_title);
      expect(button(dialog, action).getAttribute("aria-disabled")).toBe("true");
      fireEvent.submit(area.closest("form")!);
      expect(view.queryByText(messages.flow_runs_selection_changed)).toBeNull();
      expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);

      api.routes[CONTRACT] = () => ({ body: webJson });
      api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
      const retry = view.getByRole("button", { name: /^Försök igen/ });
      retry.focus();
      fireEvent.click(retry);
      await waitFor(() =>
        expect(button(dialog, action).getAttribute("aria-disabled")).not.toBe("true")
      );
      expect(document.activeElement).toBe(
        part === "review"
          ? view.getByRole("heading", { name: messages.flow_runs_summary_title })
          : area
      );
      if (part === "input") fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      fireEvent.click(button(dialog, messages.flow_runs_start_submit));
      await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
      expect(api.stub.calls.find((call) => call.method === "POST")?.init.body).toEqual({
        expected_flow_version: 4,
        input_payload_json: { json: [7] }
      });
    }
  );

  it.each(["failed", "republished", "reconnected"])(
    "guards the pending transcript before starting (%s)",
    async (result) => {
      const text = Promise.withResolvers<void>();
      let finishing = true;
      const settled = vi.fn(() => text.promise);
      const spy = vi.spyOn(recorder, "RunRecorder").mockImplementation(function PendingText({
        handleRef
      }) {
        useImperativeHandle(handleRef, () => ({
          busy: () => false,
          finishing: () => finishing,
          settled,
          liveTranscriptFor: () => undefined
        }));
        return <></>;
      });
      onTestFinished(() => {
        spy.mockRestore();
      });
      const audio = makeContract({
        steps_requiring_input: [
          makeInput({ input_format: "audio", accepted_mimetypes: ["audio/wav"] })
        ]
      });
      const { dialog, queryClient, onStarted } = await openDialog(audio);
      pickFile(dialog, new File(["RIFF"], "meeting.wav", { type: "audio/wav" }));
      await within(dialog).findByText(/Uppladdad/);
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      const start = button(dialog, messages.flow_runs_start_submit);
      fireEvent.click(start);
      fireEvent.submit(dialog.querySelector("form")!);
      expect(settled).toHaveBeenCalledOnce();
      if (result !== "failed") {
        act(() => onlineManager.setOnline(false));
        act(() => onlineManager.setOnline(true));
      }
      if (result === "reconnected") {
        finishing = false;
        await act(async () => text.resolve());
        expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
        expect(within(dialog).getByText(messages.flow_runs_start_interrupted)).toBeTruthy();
        api.routes[START] = () => ({ status: 201, body: makeRunSummary() });
        fireEvent.click(start);
        await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
        return;
      }
      api.routes[CONTRACT] = () =>
        result === "failed"
          ? { status: 503, body: { message: "Busy" } }
          : { body: { ...audio, published_flow_version: 5, tool_step_orders: [1] } };
      await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
      finishing = false;
      await act(async () => text.resolve());
      expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
      if (result === "republished") {
        await within(dialog).findByText(messages.flow_runs_selection_changed);
        fireEvent.click(button(dialog, messages.flow_runs_summary_next));
        expect(button(dialog, messages.flow_runs_start_with_tools)).toBeTruthy();
        return;
      }
      await within(dialog).findByText(messages.query_error_refresh_title);
      expect(within(dialog).queryByText(messages.flow_runs_selection_changed)).toBeNull();
      api.routes[CONTRACT] = () => ({ body: audio });
      api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
      fireEvent.click(within(dialog).getByRole("button", { name: /^Försök igen/ }));
      await waitFor(() => expect(start.getAttribute("aria-disabled")).not.toBe("true"));
      fireEvent.click(start);
      await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    }
  );

  it("reads the contract once per opening, not again when the person comes back to the tab", async () => {
    await openDialog();
    const reads = () => api.stub.calls.filter((call) => `${call.method} ${call.path}` === CONTRACT);
    expect(reads()).toHaveLength(1);

    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    focusManager.setFocused(undefined);
    await act(async () => {});
    expect(reads()).toHaveLength(1);
  });

  it("says before starting that a sensitive flow limits who may see its material", async () => {
    const { dialog } = await openDialog(contract, {
      care_data_policy: { sensitive: true, pre_approval_visibility: "uploader_and_reviewers" }
    });
    const notice = within(dialog).getByText(messages.flow_runs_sensitive_title);
    expect(within(dialog).getByText(messages.flow_runs_sensitive_body)).toBeTruthy();
    // A lasting state, not news: no live region reads it out again.
    expect(notice.closest("[role=alert]")).toBeNull();
    await expectNoAxeViolations(document.body);
  });

  it("does not mark a flow sensitive when its policy lets space members see the material", async () => {
    const { dialog } = await openDialog(contract, {
      care_data_policy: { sensitive: true, pre_approval_visibility: "space_members" }
    });
    expect(within(dialog).queryByText(messages.flow_runs_sensitive_title)).toBeNull();
  });

  it.each(["network failure", "abort", "gateway timeout"])(
    "keeps the input and reuses the start key after a %s during a tool run",
    async (failure) => {
      const { dialog, onStarted } = await openDialog(
        makeContract({
          tool_step_orders: [2],
          form_fields: [{ name: "arende", label: "Ärende", type: "text", required: true }]
        })
      );
      const submit = () => {
        fireEvent.click(button(dialog, messages.flow_runs_summary_next));
        fireEvent.click(button(dialog, messages.flow_runs_start_with_tools));
      };
      api.routes[START] = () => {
        if (failure === "abort") throw new DOMException("Aborted", "AbortError");
        if (failure === "network failure") throw new TypeError("Failed to fetch");
        return { status: 504, body: { message: "Gateway timeout", error_id: "err-7" } };
      };
      fireEvent.change(within(dialog).getByLabelText(/^Ärende/), { target: { value: "Bygglov" } });
      submit();
      const alert = await within(dialog).findByRole("alert");
      expect(alert.textContent).toContain(messages.flow_runs_start_unconfirmed);
      expect(alert.textContent).toContain(messages.flow_runs_start_check_history);
      if (failure === "gateway timeout") expect(alert.textContent).toContain("err-7");
      expect(within(dialog).queryByText(messages.flow_runs_not_started)).toBeNull();
      expect(within(dialog).getByDisplayValue("Bygglov")).toBeTruthy();
      api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
      submit();
      await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
      const keys = api.stub.calls
        .filter((entry) => `${entry.method} ${entry.path}` === START)
        .map(({ init }) => init.params?.header?.["Idempotency-Key"]);
      expect(keys[0]).toBeTruthy();
      expect(keys).toEqual([keys[0], keys[0]]);
    }
  );

  it("requires a fresh review when a legacy contract is replaced during review", async () => {
    const first = makeContract({ tool_step_orders: undefined, uses_flow_input: false });
    const { dialog, queryClient } = await openDialog(first);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const review = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(review).getByText(messages.flow_runs_tool_steps_unknown)).toBeTruthy();
    expect(
      within(dialog).getByRole("button", {
        name: messages.flow_runs_start_tools_unknown,
        description: messages.flow_runs_tool_steps_unknown
      })
    ).toBeTruthy();
    api.routes[CONTRACT] = () => ({
      body: { ...first, published_flow_version: 5, tool_step_orders: [1] }
    });
    await act(() => queryClient.invalidateQueries({ queryKey: runKeys.contract("flow-1") }));
    fireEvent.click(button(dialog, messages.flow_runs_start_tools_unknown));
    await within(dialog).findByText(messages.flow_runs_selection_changed);
    expect(api.stub.calls.some((call) => call.method === "POST")).toBe(false);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const next = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(next).getByText("Verktygsanrop i steg 1")).toBeTruthy();
    expect(button(dialog, messages.flow_runs_start_with_tools)).toBeTruthy();
  });

  it("reviews the published tool steps again after a stale start even with an older flow detail", async () => {
    const first = makeContract({
      published_flow_version: 4,
      form_fields: [{ name: "arende", label: "Ärende", type: "text", required: false }],
      tool_step_orders: []
    });
    const { dialog, onStarted } = await openDialog(first, null, [
      makeStep(1, { input_source: "tool" })
    ]);
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(within(dialog).queryByText(messages.flow_runs_fixed_tool_info)).toBeNull();
    expect(button(dialog, messages.flow_runs_start_submit).hasAttribute("aria-describedby")).toBe(
      false
    );
    api.routes[CONTRACT] = () => ({
      body: { ...first, published_flow_version: 5, tool_step_orders: [2, 4] }
    });
    api.routes[START] = () => ({
      status: 400,
      body: { code: "flow_run_stale_version", message: "Republished" }
    });
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    await within(dialog).findByText("Verktygsanrop i steg 2 och 4");
    expect(within(dialog).getByText(messages.flow_runs_version_changed)).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    const review = within(dialog).getByRole("region", { name: messages.flow_runs_summary_title });
    expect(within(review).getByText("Verktygsanrop i steg 2 och 4")).toBeTruthy();
    expect(within(review).getByText(messages.flow_runs_fixed_tool_info)).toBeTruthy();
    const starts = () => api.stub.calls.filter((call) => `${call.method} ${call.path}` === START);
    expect(starts()).toHaveLength(1);
    api.routes[START] = () => ({ status: 201, body: makeRunSummary({ status: "queued" }) });
    fireEvent.click(
      within(dialog).getByRole("button", {
        name: messages.flow_runs_start_with_tools,
        description: /Verktygsanrop i steg 2 och 4.*kan skicka uppgifter/
      })
    );
    await waitFor(() => expect(onStarted).toHaveBeenCalledOnce());
    expect(starts()[1]?.init.body).toMatchObject({ expected_flow_version: 5 });
  });

  it.each(["inline_text", "binary"])(
    "keeps the previous %s total when the server omits the counted files",
    async (kind) => {
      api.routes[START] = () => ({
        status: 400,
        body: {
          message: "Too large",
          code: "flow_run_input_exceeds_limit",
          context: { kind, measured: 9769900, ceiling: 8388608 }
        }
      });
      const audio = makeInput({
        step_id: "step-2",
        step_order: 2,
        input_format: "audio",
        required: false,
        accepted_mimetypes: ["audio/wav"]
      });
      const { dialog } = await openDialog(
        makeContract({ steps_requiring_input: [makeInput(), audio] })
      );
      FakeUpload.hold = true;
      pickFile(
        dialog,
        new File(["text"], "brev.pdf", { type: "application/pdf" }),
        new File(["scan"], "scan.pdf", { type: "application/pdf" })
      );
      await waitFor(() => expect(FakeUpload.sent).toHaveLength(2));
      act(() => {
        FakeUpload.sent[0]!.finish(true);
        FakeUpload.sent[1]!.finish(false);
      });
      FakeUpload.hold = false;
      await within(dialog).findByText(messages.flow_runs_document_text_missing_still_included);
      fireEvent.change(dialog.querySelectorAll('input[type="file"]')[1]!, {
        target: { files: [new File(["RIFF"], "ljud.wav", { type: "audio/wav" })] }
      });
      await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(3));
      fireEvent.click(button(dialog, messages.flow_runs_summary_next));
      fireEvent.click(button(dialog, messages.flow_runs_start_submit));
      const error = await within(dialog).findByText(/9,3\s*MB.*8\s*MB/);
      expect(error.textContent).not.toContain("svaren");
      fireEvent.change(within(dialog).getByLabelText(RUN_LABEL), { target: { value: "Besök" } });
      expect(dialog.contains(error)).toBe(true);
      fireEvent.click(button(dialog, "Ta bort ljud.wav"));
      expect(dialog.contains(error)).toBe(true);
      fireEvent.click(button(dialog, "Ta bort scan.pdf"));
      expect(dialog.contains(error)).toBe(true);
      pickFile(dialog, new File(["more"], "extra.pdf", { type: "application/pdf" }));
      await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(2));
      expect(dialog.contains(error)).toBe(true);
      fireEvent.click(button(dialog, "Ta bort extra.pdf"));
      expect(dialog.contains(error)).toBe(true);
      fireEvent.click(button(dialog, "Ta bort brev.pdf"));
      expect(dialog.contains(error)).toBe(true);
      expect(within(dialog).getByDisplayValue("Besök")).toBeTruthy();
      expect(api.stub.calls.filter((call) => call.method === "POST")).toHaveLength(1);
    }
  );

  it("keeps a size refusal until a replacement is actually stored", async () => {
    api.routes[START] = () => ({
      status: 400,
      body: {
        message: "Too large",
        code: "flow_run_input_exceeds_limit",
        context: {
          kind: "binary",
          file_group: "other",
          measured: 12000000,
          ceiling: 10485760,
          counted_file_ids: ["file-1"]
        }
      }
    });
    const { dialog } = await openDialog(
      makeContract({
        steps_requiring_input: [
          makeInput({ max_files: 1 }),
          makeInput({
            step_id: "step-2",
            step_order: 2,
            required: false,
            accepted_mimetypes: ["text/plain"]
          })
        ]
      })
    );
    pickFile(dialog, new File(["old"], "brev.pdf", { type: "application/pdf" }));
    await within(dialog).findByText(/Uppladdad/);
    fireEvent.change(dialog.querySelectorAll('input[type="file"]')[1]!, {
      target: { files: [new File(["note"], "text.txt", { type: "text/plain" })] }
    });
    await waitFor(() => expect(within(dialog).getAllByText(/Uppladdad/)).toHaveLength(2));
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));
    const error = await within(dialog).findByText(messages.flow_runs_input_too_large);
    fireEvent.click(button(dialog, "Ta bort text.txt"));
    expect(dialog.contains(error)).toBe(true);
    FakeUpload.hold = true;
    pickFile(dialog, new File(["new"], "ny.pdf", { type: "application/pdf" }));
    await waitFor(() => expect(FakeUpload.sent).toHaveLength(3));
    expect(dialog.contains(error)).toBe(true);
    act(() => FakeUpload.sent[2]!.finish());
    await waitFor(() => expect(dialog.contains(error)).toBe(false));
    expect(within(dialog).queryByText("brev.pdf")).toBeNull();
    expect(within(dialog).getByText("ny.pdf")).toBeTruthy();
  });

  it("shows the core's refusal at the field it names", async () => {
    api.routes[START] = () => ({
      status: 400,
      body: {
        message: "Missing required input field 'arende'.",
        code: "flow_input_required_field_empty",
        context: { field_name: "arende" }
      }
    });
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [{ name: "arende", label: "Ärende", type: "text", required: false }]
      })
    );
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    fireEvent.click(button(dialog, messages.flow_runs_start_submit));

    // The form comes back with the refusal at the field.
    expect(
      await within(dialog).findByText(messages.flow_error_flow_input_required_field_empty)
    ).toBeTruthy();
    expect(document.activeElement).toBe(within(dialog).getByLabelText(/^Ärende/));
  });

  it("says why a flow that needs speaker labels cannot run", async () => {
    const { dialog } = await openDialog(
      makeContract({
        form_fields: [{ name: "arende", label: "Ärende", type: "text", required: false }],
        transcription: {
          live: { available: false },
          speaker_labels: {
            default: true,
            required: true,
            selectable: false,
            unavailable_reason: "not_chosen"
          }
        }
      })
    );
    expect(within(dialog).getByText(messages.flow_runs_speakers_blocked_title)).toBeTruthy();
    fireEvent.click(button(dialog, messages.flow_runs_summary_next));
    expect(await within(dialog).findByText(messages.flow_runs_blocked)).toBeTruthy();
    expect(api.stub.calls.filter((call) => call.method === "POST")).toEqual([]);
  });
});

describe("StartRunDialog on a phone", () => {
  it("takes the whole screen, stacks the footer with the primary action first and has nothing to drag", async () => {
    const standard = (await openDialog()).dialog.className;
    cleanup();

    setViewport("phone");
    const { dialog } = await openDialog();
    // The fullscreen variant is another set of the dialog's own classes.
    expect(dialog.className).not.toBe(standard);
    const next = button(dialog, messages.flow_runs_summary_next);
    const cancel = button(dialog, "Avbryt");
    expect(next.parentElement).toBe(cancel.parentElement);
    // The primary action is on top, and first in the DOM, so Tab goes the way the eye does.
    expect(next.parentElement?.className).toContain("flex-col");
    expect(next.parentElement?.className).not.toContain("flex-col-reverse");
    expect(Boolean(next.compareDocumentPosition(cancel) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(
      true
    );
    expect(within(dialog).getByText("Välj filer")).toBeTruthy();
    expect(within(dialog).queryByText(/dra hit/)).toBeNull();
  });

  describe("an audio step", () => {
    const audio = {
      ...contract,
      steps_requiring_input: [
        makeInput({
          label: "Ljud",
          input_format: "audio",
          accepted_mimetypes: ["audio/wav"]
        })
      ]
    };
    const pieces = (dialog: HTMLElement) => ({
      recording: within(dialog).getByText(messages.flow_transcript_rec_heading),
      file: dialog.querySelector<HTMLInputElement>("input[type=file]")!,
      name: within(dialog).getByLabelText(RUN_LABEL)
    });

    it("puts recording first and the run's name last on a phone", async () => {
      setViewport("phone");
      const { dialog } = await openDialog(audio);
      const { recording, file, name } = pieces(dialog);
      expect(before(recording, file)).toBe(true);
      expect(before(file, name)).toBe(true);
    });

    it("keeps recording first when the phone is held sideways", async () => {
      setViewport({ width: 844, height: 390, pointer: "coarse" });
      const { dialog } = await openDialog(audio);
      const { recording, file, name } = pieces(dialog);
      expect(before(recording, file)).toBe(true);
      expect(before(file, name)).toBe(true);
    });

    it("names the step's recording and file together, for a screen reader", async () => {
      const { dialog } = await openDialog(audio);
      const group = within(dialog).getByRole("group", { name: /^Ljud/ });
      const { recording, file } = pieces(dialog);
      expect(group.contains(recording)).toBe(true);
      expect(group.contains(file)).toBe(true);
    });

    it("keeps the file above the recording and the run's name last for a mouse", async () => {
      const { dialog } = await openDialog(audio);
      const { recording, file, name } = pieces(dialog);
      expect(before(file, recording)).toBe(true);
      expect(before(recording, name)).toBe(true);
    });

    it("keeps the file above the recording on a narrow window with a mouse", async () => {
      setViewport({ width: 600, height: 800, pointer: "fine" });
      const { dialog } = await openDialog(audio);
      const { recording, file } = pieces(dialog);
      expect(before(file, recording)).toBe(true);
    });
  });

  it("keeps the whole screen when the phone is held sideways, where it is as short as ever", async () => {
    const standard = (await openDialog()).dialog.className;
    cleanup();

    setViewport({ width: 844, height: 390, pointer: "coarse" });
    const { dialog } = await openDialog();
    expect(dialog.className).not.toBe(standard);
    cleanup();

    // A tablet held upright is tall: its dialog stays the centred one.
    setViewport("tablet-portrait");
    expect((await openDialog()).dialog.className).toBe(standard);
  });

  it("keeps the dialog, its row of buttons and the drag wording for a mouse", async () => {
    const { dialog } = await openDialog();
    const next = button(dialog, messages.flow_runs_summary_next);
    const cancel = button(dialog, "Avbryt");
    expect(next.parentElement?.className).toContain("justify-end");
    expect(next.parentElement?.className).not.toContain("flex-col");
    // A row reads left to right: Avbryt, then Fortsätt, in Tab order too.
    expect(Boolean(cancel.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(
      true
    );
    expect(within(dialog).getByText("Välj filer eller dra hit dem")).toBeTruthy();
  });

  it("swaps the file of a step that takes one when another is picked", async () => {
    const { dialog } = await openDialog({
      ...contract,
      steps_requiring_input: [makeInput({ step_id: "step-1", label: "Brevet", max_files: 1 })]
    });
    pickFile(dialog, new File(["%PDF"], "forsta.pdf", { type: "application/pdf" }));
    expect(await within(dialog).findByText(/Uppladdad/)).toBeTruthy();
    pickFile(dialog, new File(["%PDF"], "andra.pdf", { type: "application/pdf" }));

    await waitFor(() => expect(within(dialog).queryByText("forsta.pdf")).toBeNull());
    expect(within(dialog).getByText("andra.pdf")).toBeTruthy();
    expect(within(dialog).queryByText(/Steget tar högst/)).toBeNull();
  });
});
