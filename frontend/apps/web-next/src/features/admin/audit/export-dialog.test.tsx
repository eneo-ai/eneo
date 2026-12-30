// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EneoApiError } from "@/lib/api/errors";
import { renderInApp, testQueryClient } from "@/test/render";

const api = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ browserApi: api }));
const save = vi.hoisted(() => vi.fn());
vi.mock("@/features/files/signed-file-url", () => ({ saveUrl: save }));
const toastApiError = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/toast", () => ({ toastApiError }));

import { AUDIT_LOGS_KEY } from "./audit";
import { ExportDialog } from "./export-dialog";

/** The ids of the exports that the server was asked to cancel. */
const cancelled = () =>
  api.POST.mock.calls.flatMap(([path, options]) =>
    path.endsWith("/cancel") ? [options.params.path.job_id] : []
  );

async function flush(ms = 20) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  api.GET.mockReset();
  api.POST.mockReset();
  save.mockReset();
  toastApiError.mockReset();
});

describe("ExportDialog", () => {
  it("rechecks the bound session and gets a fresh signed URL when download is requested", async () => {
    api.POST.mockResolvedValue({ data: { job_id: "job-1" }, response: new Response("{}") });
    // download_url is the credential-authenticated route for API clients; the
    // browser streams the short-lived signed link instead.
    const completed = {
      job_id: "job-1",
      status: "completed",
      progress: 100,
      download_url: "/api/v1/audit/logs/export/job-1/download"
    };
    api.GET.mockResolvedValueOnce({
      data: {
        ...completed,
        signed_download_url: "/api/v1/audit/logs/export/job-1/signed-download?token=old"
      },
      response: new Response("{}")
    });
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();
    api.GET.mockResolvedValueOnce({
      data: {
        ...completed,
        signed_download_url: "/api/v1/audit/logs/export/job-1/signed-download?token=fresh"
      },
      response: new Response("{}")
    });
    fireEvent.click(screen.getByRole("button", { name: "Ladda ner" }));
    await flush();
    expect(api.GET).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenCalledExactlyOnceWith(
      "/api/v1/audit/logs/export/job-1/signed-download?token=fresh",
      ""
    );
    api.GET.mockRejectedValueOnce(new EneoApiError("Session changed", { status: 401, code: 9090 }));
    fireEvent.click(screen.getByRole("button", { name: "Ladda ner" }));
    await flush();
    expect(save).toHaveBeenCalledTimes(1);
  });
  it("stops polling an export job whose status is gone", async () => {
    api.POST.mockResolvedValue({ data: { job_id: "job-1" }, response: new Response("{}") });
    api.GET.mockResolvedValueOnce({
      data: { job_id: "job-1", status: "processing", progress: 40 },
      response: new Response("{}")
    }).mockRejectedValue(new EneoApiError("Not found", { status: 404 }));

    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();
    expect(api.GET).toHaveBeenCalledTimes(1);

    // The next poll finds the job expired; the dialog says so and asks no more.
    await flush(2_000);
    expect(api.GET).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/Exporten har gått ut/, { selector: "p" })).toBeTruthy();
    // There is nothing left to cancel.
    expect(screen.queryByRole("button", { name: "Avbryt" })).toBeNull();
    expect(screen.getByRole("button", { name: "Försök igen" })).toBeTruthy();

    await flush(10_000);
    expect(api.GET).toHaveBeenCalledTimes(2);
  });

  it("keeps focus in the dialog from one step to the next", async () => {
    let started: (answer: object) => void = () => {};
    api.POST.mockReturnValueOnce(new Promise((resolve) => (started = resolve)));
    const answer = (data: object) => ({ data, response: new Response("{}") });
    const status = (data: object) =>
      api.GET.mockResolvedValue(answer({ job_id: "job-1", ...data }));
    status({ status: "processing", progress: 40 });
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    const press = async (name: string) => {
      const button = screen.getByRole("button", { name });
      button.focus();
      fireEvent.keyDown(button, { key: "Enter" });
      fireEvent.click(button);
      await flush();
      return button;
    };
    const title = screen.getByRole("heading", { name: "Exportera" });

    // Until the export exists, its button is there, busy, and is not pressed twice.
    const start = await press("Exportera");
    expect(document.activeElement).toBe(start);
    expect(start.getAttribute("aria-busy")).toBe("true");
    fireEvent.click(start);
    expect(api.POST).toHaveBeenCalledOnce();

    started(answer({ job_id: "job-1" }));
    await flush();
    expect(screen.getByRole("progressbar")).toBeTruthy();
    expect(document.activeElement).toBe(title);

    // Done while the button that cancels it had focus
    screen.getByRole("button", { name: "Avbryt" }).focus();
    status({ status: "failed", error_message: "Disken är full" });
    await flush(2_000);
    expect(screen.getByText("Disken är full", { selector: "p" })).toBeTruthy();
    expect(document.activeElement).toBe(title);

    // The button to try again is where the one that starts an export is.
    await press("Försök igen");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Exportera" }));
  });

  it("says that an export is being cancelled until the server has ended it", async () => {
    const answer = (data: object) => ({ data, response: new Response("{}") });
    const status = (job_id: string, data: object) =>
      api.GET.mockResolvedValue(answer({ job_id, progress: 40, ...data }));
    api.POST.mockResolvedValueOnce(answer({ job_id: "job-1" }));
    status("job-1", { status: "processing" });
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    const press = async (name: string) => {
      fireEvent.click(screen.getByRole("button", { name }));
      await flush();
    };
    const says = (text: string) => screen.queryByText(text, { selector: "p" });
    await press("Exportera");

    // Refused, the export goes on and can be cancelled again.
    api.POST.mockRejectedValueOnce(new EneoApiError("Busy", { status: 503 }));
    await press("Avbryt");
    expect(says("Exporterar...")).toBeTruthy();

    api.POST.mockResolvedValue(answer({ status: "cancellation_requested" }));
    await press("Avbryt");
    expect(says("Avbryter...")).toBeTruthy();
    await press("Avbryt");
    await flush(2_000);
    expect(says("Avbryter...")).toBeTruthy();
    expect(api.POST).toHaveBeenCalledTimes(3); // the start and two cancellations

    status("job-1", { status: "cancelled" });
    await flush(2_000);
    expect(says("Exporten avbröts")).toBeTruthy();

    // The next export is not taken for the one that was cancelled.
    api.POST.mockResolvedValueOnce(answer({ job_id: "job-2" }));
    status("job-2", { status: "processing" });
    await press("Försök igen");
    await press("Exportera");
    expect(says("Exporterar...")).toBeTruthy();
  });

  it("shows an export that was over when it was cancelled, without an error", async () => {
    const answer = (data: object) => ({ data, response: new Response("{}") });
    api.POST.mockResolvedValueOnce(answer({ job_id: "job-1" }));
    api.GET.mockResolvedValueOnce(answer({ job_id: "job-1", status: "processing", progress: 90 }));
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();

    api.GET.mockResolvedValue(answer({ job_id: "job-1", status: "completed", progress: 100 }));
    api.POST.mockRejectedValueOnce(new EneoApiError("Cannot be cancelled", { status: 400 }));
    fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
    await flush();
    expect(screen.getByRole("button", { name: "Ladda ner" })).toBeTruthy();
    expect(toastApiError).not.toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
  });

  it("cancels an export that runs when the dialog is closed", async () => {
    const answer = (data: object) => ({ data, response: new Response("{}") });
    api.POST.mockResolvedValueOnce(answer({ job_id: "job-1" }));
    api.GET.mockResolvedValue(answer({ job_id: "job-1", status: "processing", progress: 40 }));
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();

    // Nobody can get its file any more. A refusal is no concern of whoever closed it.
    api.POST.mockRejectedValueOnce(new EneoApiError("Busy", { status: 503 }));
    fireEvent.click(screen.getByRole("button", { name: "Stäng" }));
    await flush();
    expect(cancelled()).toEqual(["job-1"]);
    expect(toastApiError).not.toHaveBeenCalled();
  });

  it("follows an export that the server could not tell about at first", async () => {
    const answer = (data: object) => ({ data, response: new Response("{}") });
    api.POST.mockResolvedValueOnce(answer({ job_id: "job-1" }));
    api.GET.mockRejectedValueOnce(new EneoApiError("Busy", { status: 503 })).mockResolvedValue(
      answer({ job_id: "job-1", status: "processing", progress: 40 })
    );
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();
    const isUnknown = () => screen.queryAllByText("Kunde inte kontrollera exportstatus").length > 0;
    expect(isUnknown()).toBe(true);
    expect(screen.queryByRole("progressbar")).toBeNull();

    await flush(2_000);
    expect(isUnknown()).toBe(false);
    expect(screen.getByRole("progressbar")).toBeTruthy();
  });

  it.each(["Avbryt", "Stäng"])(
    "cancels an export that the server cannot tell about: %s",
    async (name) => {
      const answer = (data: object) => ({ data, response: new Response("{}") });
      api.POST.mockResolvedValueOnce(answer({ job_id: "job-1" })).mockResolvedValue(
        answer({ status: "cancellation_requested" })
      );
      api.GET.mockRejectedValue(new EneoApiError("Busy", { status: 503 }));
      renderInApp(
        <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
      );
      fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
      await flush();
      // It can be asked about again. A new export would leave this one running.
      expect(screen.getAllByRole("button", { name: /^Försök igen/ })).toHaveLength(1);

      fireEvent.click(screen.getByRole("button", { name }));
      await flush();
      expect(cancelled()).toEqual(["job-1"]);
    }
  );

  it.each([
    { was: "failed", GET: { data: { status: "failed", progress: 40 } } },
    { was: "cancelled", GET: { data: { status: "cancelled", progress: 40 } } },
    { was: "gone", GET: new EneoApiError("Not found", { status: 404 }) }
  ])("does not cancel an export that is over: $was", async ({ GET }) => {
    api.POST.mockResolvedValueOnce({ data: { job_id: "job-1" }, response: new Response("{}") });
    if (GET instanceof Error) api.GET.mockRejectedValue(GET);
    else api.GET.mockResolvedValue({ ...GET, response: new Response("{}") });
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "Försök igen" }));
    await flush();
    expect(cancelled()).toEqual([]);
    expect(screen.getByRole("button", { name: "Exportera" })).toBeTruthy();
  });

  it("cancels an export when it is closed while the export starts", async () => {
    let started: (answer: object) => void = () => {};
    api.POST.mockReturnValueOnce(new Promise((resolve) => (started = resolve)));
    const onOpenChange = vi.fn();
    renderInApp(
      <ExportDialog
        open
        onOpenChange={onOpenChange}
        filters={{ page: 1, actions: [], search: "" }}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();
    // The file gets the format it was asked for with.
    const format = screen.getByRole("combobox", { name: "Exportformat" });
    expect(format).toHaveProperty("disabled", true);

    fireEvent.click(screen.getByRole("button", { name: "Avbryt" }));
    expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
    expect(cancelled()).toEqual([]); // until it has an id
    started({ data: { job_id: "job-1" }, response: new Response("{}") });
    await flush();
    expect(cancelled()).toEqual(["job-1"]);

    // Opened again, the dialog asks for a new one.
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(api.GET).not.toHaveBeenCalled();
    expect(format).toHaveProperty("disabled", false);
    expect(screen.getByRole("button", { name: "Exportera" }).getAttribute("aria-busy")).toBeNull();
  });

  it.each([
    { request: "start", status: 401, listAsks: true },
    { request: "start", status: 500, listAsks: false },
    { request: "cancellation", status: 401, listAsks: true },
    { request: "cancellation", status: 500, listAsks: false }
  ])(
    "after it is closed, tells the list about a refused $request ($status) only when access has ended",
    async ({ request, status, listAsks }) => {
      let start: (answer: object | Promise<never>) => void = () => {};
      api.POST.mockReturnValueOnce(new Promise((resolve) => (start = resolve)));
      const queryClient = testQueryClient();
      queryClient.setQueryData(AUDIT_LOGS_KEY, {});
      renderInApp(
        <ExportDialog
          open
          onOpenChange={() => {}}
          filters={{ page: 1, actions: [], search: "" }}
        />,
        { queryClient }
      );
      fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
      await flush();
      fireEvent.click(screen.getByRole("button", { name: "Stäng" }));
      const refusal = Promise.reject(new EneoApiError("Refused", { status }));
      if (request === "cancellation") {
        api.POST.mockReturnValueOnce(refusal);
        start({ data: { job_id: "job-1" }, response: new Response("{}") });
      } else start(refusal);
      await flush();

      expect(cancelled()).toEqual(request === "cancellation" ? ["job-1"] : []);
      expect(queryClient.getQueryState(AUDIT_LOGS_KEY)?.isInvalidated).toBe(listAsks);
      expect(toastApiError).not.toHaveBeenCalled();
    }
  );

  it("leaves focus where the user has moved it while the export starts", async () => {
    let started: (answer: object) => void = () => {};
    api.POST.mockReturnValueOnce(new Promise((resolve) => (started = resolve)));
    api.GET.mockResolvedValue({ data: { status: "processing" }, response: new Response("{}") });
    renderInApp(
      <ExportDialog open onOpenChange={() => {}} filters={{ page: 1, actions: [], search: "" }} />
    );
    fireEvent.click(screen.getByRole("button", { name: "Exportera" }));
    await flush();
    const close = screen.getByRole("button", { name: "Stäng" });
    close.focus();
    started({ data: { job_id: "job-1" }, response: new Response("{}") });
    await flush();
    expect(screen.getByRole("progressbar")).toBeTruthy();
    expect(document.activeElement).toBe(close);
  });
});
