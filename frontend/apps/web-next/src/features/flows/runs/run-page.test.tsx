// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { focusManager, onlineManager } from "@tanstack/react-query";
import { Profiler, Suspense } from "react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import messages from "@/lib/i18n/messages/sv.json";
import type { Permission } from "@/lib/auth/permissions";
import { toast } from "@/lib/toast";
import { expectNoAxeViolations } from "@/test/axe";
import { router } from "@/test/navigation";
import { renderInApp, testAppContext, testQueryClient } from "@/test/render";
import { setViewport } from "@/test/setup-dom";
import { makeSpace } from "@/features/spaces/testing/space-fixture";
import { makeFlow } from "../flow-fixtures";
import { flowKeys } from "../flows-api";
import {
  makeCheckpoint,
  makeResultFile,
  makeRunDetail,
  makeRunGraph,
  makeRunStep,
  makeRunSummary
} from "./run-fixtures";
import { runKeys, type RunDetail, type RunSummary } from "./runs-api";

const state = vi.hoisted(() => ({
  announce: vi.fn(),
  routes: {} as Record<string, (init: never) => { status?: number; body: unknown }>,
  stub: null as unknown as ReturnType<typeof import("../editor/testing/fixtures").apiStub>
}));

vi.mock("@/lib/api/browser", async () => {
  const { apiStub } = await import("../editor/testing/fixtures");
  state.stub = apiStub(new Proxy({}, { get: (_target, key: string) => state.routes[key] }));
  return { browserApi: state.stub.client };
});
vi.mock("@/lib/navigation", () => import("@/test/navigation"));
vi.mock("@astryxdesign/core/hooks", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@astryxdesign/core/hooks")>()),
  useAnnounce: () => state.announce
}));
vi.mock("@/features/spaces/use-space", async () => {
  const { useSpaceFromQuery } = await import("@/features/spaces/testing/space-query");
  const { makeSpace: space } = await import("@/features/spaces/testing/space-fixture");
  return { useSpace: () => useSpaceFromQuery(() => space({})) };
});

import { FlowRunCard } from "../chat/flow-run-card";
import { FlowRunPage } from "./run-page";

const STATUS = "GET /api/v1/flows/{id}/runs/{run_id}/status/";
const GRAPH = "GET /api/v1/flows/{id}/graph/";
const DETAIL = "GET /api/v1/flows/{id}/runs/{run_id}/";
const STEPS = "GET /api/v1/flows/{id}/runs/{run_id}/steps/";
const REVIEW = "GET /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/active/";
const EVIDENCE = "GET /api/v1/flows/{id}/runs/{run_id}/evidence/";

const graph = makeRunGraph([
  { order: 1, label: "Sammanfatta", status: "completed" },
  { order: 2, label: "Skriv svar", status: "completed" }
]);
/** A run that failed in its first step: nothing for a retry to reuse. */
const firstStepFailed = makeRunGraph([
  { order: 1, label: "Sammanfatta", status: "failed" },
  { order: 2, label: "Skriv svar", status: null }
]);

/** A failed run's error, by its code, retryable or not. */
function failedWith(
  code: string,
  retryable: boolean,
  extra: Partial<RunDetail["error"] & object> = {},
  flowVersion = 3
) {
  const failed = makeRunSummary({ status: "failed", flow_version: flowVersion });
  answerRun(
    failed,
    makeRunDetail({
      ...failed,
      result: null,
      error: { code, message: "technical", details: null, retryable, ...extra }
    } as Partial<RunDetail>)
  );
}

function answerRun(summary: RunSummary, detail: RunDetail = makeRunDetail(summary)) {
  state.routes[STATUS] = () => ({ body: summary });
  state.routes[GRAPH] = () => ({ body: graph });
  state.routes[DETAIL] = () => ({ body: detail });
  state.routes[STEPS] = () => ({ body: [makeRunStep(1), makeRunStep(2)] });
}

function answerEvidence() {
  state.routes[EVIDENCE] = () => ({
    body: {
      run: makeRunSummary(),
      debug_export: {
        run: { run_id: "run-1", summary: null },
        security: { redaction_applied: false }
      },
      step_attempts: [],
      provider_calls: {
        count: 0,
        items: [],
        has_more: false,
        next_after_event_id: null,
        total_count: 0
      },
      knowledge_traces: []
    }
  });
}

function calls(route: string) {
  return state.stub.calls.filter((call) => `${call.method} ${call.path}` === route);
}

/** Holds the answers to `route` (asked as usual) until the returned function is called. */
function holdAnswers(route: string) {
  const [method] = route.split(" ");
  if (method !== "GET" && method !== "PATCH" && method !== "POST")
    throw new Error(`Unsupported route: ${route}`);
  const gate = Promise.withResolvers<void>();
  const request = state.stub.client[method];
  const spy = vi.spyOn(state.stub.client, method).mockImplementation((path, init) => {
    const answer = request(path, init);
    return `${method} ${path}` === route ? gate.promise.then(() => answer) : answer;
  });
  onTestFinished(() => spy.mockRestore());
  return gate.resolve;
}

/** Answers `route` (asked as usual) `ms` after it is asked; for fake timers. */
function delayAnswers(route: string, ms: number) {
  const get = state.stub.client.GET;
  const spy = vi.spyOn(state.stub.client, "GET").mockImplementation((path, init) => {
    const answer = get(path, init);
    if (`GET ${path}` !== route) return answer;
    return new Promise((resolve) => setTimeout(resolve, ms)).then(() => answer);
  });
  onTestFinished(() => spy.mockRestore());
}

/** The person leaves the tab and comes back to it, after the app's 30 s. */
async function comeBack() {
  await act(() => vi.advanceTimersByTimeAsync(31_000));
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  focusManager.setFocused(undefined);
  await act(() => vi.advanceTimersByTimeAsync(100));
}

/** The result's own section: each step has a copy button of the same name. */
async function resultSection() {
  const heading = await screen.findByRole("heading", {
    level: 2,
    name: messages.flow_runs_result_heading
  });
  return within(heading.closest("section")!);
}

function renderRun(
  permissions: Permission[] = ["flows_view", "flows_run"],
  onCommit: () => void = () => {},
  retries?: { retry: number; retryDelay: number }
) {
  const queryClient = testQueryClient();
  if (retries) {
    // The app retries a failed read with a backoff; the test client fails at once by default.
    const defaults = queryClient.getDefaultOptions();
    queryClient.setDefaultOptions({ ...defaults, queries: { ...defaults.queries, ...retries } });
  }
  const flow = makeFlow({ published_version: 3 });
  queryClient.setQueryData(flowKeys.flow(flow.id), flow);
  queryClient.setQueryData(["spaces", "space-1"], makeSpace({}));
  return renderInApp(
    <Suspense>
      <Profiler id="run-page" onRender={onCommit}>
        <FlowRunPage flowId="flow-1" runId="run-1" />
      </Profiler>
    </Suspense>,
    { queryClient, appContext: testAppContext({ permissions }) }
  );
}

beforeEach(() => {
  state.routes = {};
});

afterEach(() => {
  cleanup();
  state.stub.calls.length = 0;
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("FlowRunPage", () => {
  it("shows a finished run's result, its steps and what it used", async () => {
    answerRun(makeRunSummary());
    const { container } = renderRun();

    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 })).toBeTruthy();
    // The heading names the run in full; the trail ends on a short "Körning", so it stays on one line.
    const trail = screen.getByRole("navigation", { name: /./ });
    const current = within(trail).getByText(messages.flow_runs_run_title_plain);
    expect(current.closest("[aria-current='page']")).toBeTruthy();
    const steps = screen.getByRole("heading", { level: 2, name: messages.flow_runs_steps_heading });
    expect(steps).toBeTruthy();
    const first = await screen.findByRole("article", { name: "Steg 1: Sammanfatta" });
    expect(within(first).queryByText("Resultat från steg 1")).toBeNull();
    fireEvent.click(within(first).getByRole("button", { name: messages.flow_runs_step_output }));
    expect(within(first).getByText("Resultat från steg 1")).toBeTruthy();
    expect(within(first).getByText(messages.flow_runs_step_status_completed)).toBeTruthy();
    expect(screen.getByText(/^1\s500 totalt \(1\s200 in, 300 ut\)/)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_usage_tokens_explainer)).toBeTruthy();
    expect(screen.getByText("Startad av Anna Lind")).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_runs_cancel })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("copies the result from its heading: the text, or the structured value as JSON", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    const text = await resultSection();
    fireEvent.click(text.getByRole("button", { name: messages.flow_run_more_copy_output }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("Beslutet är fattat."));
    cleanup();

    const summary = makeRunSummary();
    answerRun(
      summary,
      makeRunDetail({
        ...summary,
        result: { kind: "structured", output_contract: null, value: { beslut: "bifall" } }
      })
    );
    renderRun();
    await screen.findByText("bifall");
    const structured = await resultSection();
    fireEvent.click(structured.getByRole("button", { name: messages.flow_run_more_copy_output }));
    await waitFor(() =>
      expect(writeText).toHaveBeenLastCalledWith(JSON.stringify({ beslut: "bifall" }, null, 2))
    );
  });

  it("offers no copy of a result that is a file or a shortened text, or of none yet", async () => {
    const file = makeResultFile();
    const summary = makeRunSummary();
    for (const result of [
      { kind: "artifact", files: [file] },
      { kind: "file_backed_text", preview: "Början av texten", file },
      null
    ] as RunDetail["result"][]) {
      answerRun(summary, makeRunDetail({ ...summary, result }));
      renderRun();
      const section = await resultSection();
      expect(
        section.queryByRole("button", { name: messages.flow_run_more_copy_output })
      ).toBeNull();
      cleanup();
    }
  });

  it("shows what a run was started with as plain text, under the page's word for it", async () => {
    const summary = makeRunSummary();
    answerRun(summary, makeRunDetail({ ...summary, input_payload_json: { text: "Ärendet." } }));
    renderRun();

    fireEvent.click(
      await screen.findByRole("button", { name: messages.flow_runs_form_answers_heading })
    );
    const heading = screen.getByRole("heading", {
      level: 2,
      name: messages.flow_runs_form_answers_heading
    });
    const section = heading.closest("section")!;
    expect(within(section).getByText("Ärendet.")).toBeTruthy();
    expect(within(section).queryByText("text")).toBeNull();
  });

  it("names a form's answers by their fields", async () => {
    const summary = makeRunSummary();
    answerRun(summary, makeRunDetail({ ...summary, input_payload_json: { ärende: "Bygglov" } }));
    renderRun();

    const fold = await screen.findByRole("button", {
      name: messages.flow_runs_form_answers_heading
    });
    expect(within(fold.closest("section")!).getByText("ärende")).toBeTruthy();
  });

  it("offers neither knowledge nor trace when the core would not let the caller read the evidence", async () => {
    const summary = makeRunSummary();
    answerRun(
      summary,
      makeRunDetail({
        ...summary,
        evidence_access: {
          can_read_evidence: false,
          can_export_redacted: false,
          can_export_raw: false,
          read_refusal_code: "insufficient_tenant_permission",
          redacted_export_refusal_code: "insufficient_tenant_permission",
          raw_export_refusal_code: "insufficient_tenant_permission"
        }
      })
    );
    renderRun(["flows_view", "flows_run", "flows_trace", "admin"]);

    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(
      screen.queryByRole("heading", { name: messages.flow_runs_knowledge_heading })
    ).toBeNull();
    expect(
      screen.queryByRole("heading", { name: messages.flow_run_extras_trace_heading })
    ).toBeNull();
    // The support ids stay, folded under a name that promises no evidence.
    const technical = screen.getByRole("button", {
      name: messages.flow_run_extras_failure_technical
    });
    expect(within(technical.closest("section")!).getAllByText("trace-1").length).toBeGreaterThan(0);
  });

  it("folds what it was started with, what it used and the evidence at every width, the steps open", async () => {
    for (const viewport of [
      "tablet-portrait",
      { width: 1440, height: 900, pointer: "fine" }
    ] as const) {
      setViewport(viewport);
      answerRun(makeRunSummary());
      renderRun();
      await screen.findByText("Beslutet är fattat.");
      expect(
        screen.getByRole("heading", { level: 2, name: messages.flow_runs_steps_heading })
      ).toBeTruthy();
      expect(screen.queryByRole("button", { name: messages.flow_runs_steps_heading })).toBeNull();
      for (const name of [
        messages.flow_runs_form_answers_heading,
        messages.flow_runs_usage_heading,
        messages.flow_run_extras_trace_heading
      ]) {
        expect(screen.getByRole("button", { name }).getAttribute("aria-expanded")).toBe("false");
      }
      cleanup();
    }
  });

  it("says why a run failed in the catalog's words and offers a retry", async () => {
    const failed = makeRunSummary({ status: "failed" });
    answerRun(
      failed,
      makeRunDetail({
        ...failed,
        result: null,
        error: {
          code: "flow_step_timeout",
          message: "step 2 timed out",
          details: null,
          retryable: false
        }
      } as Partial<RunDetail>)
    );
    state.routes["POST /api/v1/flows/{id}/runs/{run_id}/retry/"] = () => ({
      status: 201,
      body: {
        created: true,
        first_executed_step_order: 2,
        reused_step_orders: [1],
        source_run_id: "run-1",
        run: makeRunSummary({ id: "run-2", status: "queued" })
      }
    });
    const { container } = renderRun();

    expect(await screen.findByText(messages.flow_error_flow_step_timeout)).toBeTruthy();
    expect(screen.queryByText("step 2 timed out")).toBeNull();
    await expectNoAxeViolations(container);

    fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_retry }));
    await waitFor(() =>
      expect(router.push).toHaveBeenCalledWith("/spaces/space-1/flows/flow-1/runs/run-2")
    );
    const retry = calls("POST /api/v1/flows/{id}/runs/{run_id}/retry/")[0];
    expect(
      (retry?.init as { params?: { header?: Record<string, string> } }).params?.header?.[
        "Idempotency-Key"
      ]
    ).toBeTruthy();
  });

  it("says a retry was already started, with a link to it, instead of opening it", async () => {
    const failed = makeRunSummary({ status: "failed" });
    answerRun(failed, makeRunDetail({ ...failed, result: null } as Partial<RunDetail>));
    state.routes["POST /api/v1/flows/{id}/runs/{run_id}/retry/"] = () => ({
      status: 200,
      body: {
        created: false,
        first_executed_step_order: 2,
        reused_step_orders: [1],
        source_run_id: "run-1",
        run: makeRunSummary({ id: "run-2", status: "completed" })
      }
    });
    renderRun();

    fireEvent.click(await screen.findByRole("button", { name: messages.flow_runs_retry }));
    expect(await screen.findByText(messages.flow_runs_retry_replayed)).toBeTruthy();
    const link = screen.getByRole("link", { name: messages.flow_runs_retry_replayed_open });
    expect(link.getAttribute("href")).toBe("/spaces/space-1/flows/flow-1/runs/run-2");
    expect(router.push).not.toHaveBeenCalled();
  });

  it("guides a failed run with its error's facts and keeps the technical detail closed", async () => {
    const failed = makeRunSummary({ status: "failed" });
    answerRun(
      failed,
      makeRunDetail({
        ...failed,
        result: null,
        error: {
          code: "flow_step_timeout",
          message: "step 2 timed out after 300s",
          step_order: 2,
          details: {
            step_description: "Skriv svar",
            phase: "provider_request",
            provider_work_may_have_completed: true
          },
          retryable: true
        }
      } as Partial<RunDetail>)
    );
    const { container } = renderRun();

    expect(await screen.findByText("Körningen stannade i steg 2: Skriv svar.")).toBeTruthy();
    expect(screen.getByText(messages.flow_run_extras_failure_provider_unknown)).toBeTruthy();
    expect(screen.getByText(messages.flow_run_extras_failure_retryable)).toBeTruthy();
    expect(screen.queryByText("step 2 timed out after 300s")).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: messages.flow_run_extras_failure_technical })
    );
    expect(screen.getByText("step 2 timed out after 300s")).toBeTruthy();
    expect(screen.getByText("flow_step_timeout")).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("shows a step's prompt and model settings when asked, and the run's webhook deliveries", async () => {
    // A plain POST that was given up fails its run.
    const summary = makeRunSummary({ status: "failed" });
    answerRun(
      summary,
      makeRunDetail({
        ...summary,
        webhook_deliveries: [
          {
            id: "delivery-1",
            step_id: "step-2",
            step_order: 2,
            attempt_no: 1,
            delivery_status: "dead_lettered",
            delivery_attempts: 5,
            dead_lettered_at: "2026-10-21T09:00:00Z",
            created_at: "2026-10-21T08:01:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            state: "dead_lettered"
          }
        ]
      })
    );
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1, {
          effective_prompt: "Sammanfatta ärendet: Bygglov",
          effective_prompt_truncated: true,
          model_parameters_json: { temperature: 0.2 }
        }),
        makeRunStep(2)
      ]
    });
    const { container } = renderRun();

    const first = await screen.findByRole("article", { name: "Steg 1: Sammanfatta" });
    expect(within(first).queryByText("Sammanfatta ärendet: Bygglov")).toBeNull();
    fireEvent.click(
      await within(first).findByRole("button", { name: messages.flow_run_extras_prompt_heading })
    );
    expect(within(first).getByText("Sammanfatta ärendet: Bygglov")).toBeTruthy();
    expect(within(first).getByText(messages.flow_run_extras_prompt_truncated)).toBeTruthy();
    expect(within(first).getByText(messages.temperature)).toBeTruthy();
    expect(
      within(first).getByRole("button", { name: messages.flow_run_more_copy_prompt })
    ).toBeTruthy();
    const second = screen.getByRole("article", { name: "Steg 2: Skriv svar" });
    expect(
      within(second).queryByRole("button", { name: messages.flow_run_extras_prompt_heading })
    ).toBeNull();

    const deliveries = screen.getByRole("region", {
      name: messages.flow_run_extras_webhook_heading
    });
    const [delivery] = within(deliveries).getAllByRole("listitem");
    expect(within(delivery!).getByText("Steg 2: Skriv svar")).toBeTruthy();
    expect(
      within(delivery!).getByText(messages.flow_run_extras_webhook_dead_lettered)
    ).toBeTruthy();
    expect(delivery!.textContent).toContain("5 försök");
    // Given up: no attempt is left for the note about trying again.
    expect(within(deliveries).queryByText(messages.flow_run_extras_webhook_retry_note)).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("names the files a step received, with a download for each", async () => {
    answerRun(makeRunSummary());
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1, {
          runtime_input_file_ids: ["file-a", "file-b"],
          runtime_input_files: [
            { file_id: "file-a", name: "underlag.pdf", mimetype: "application/pdf" }
          ]
        }),
        makeRunStep(2)
      ]
    });
    const { container } = renderRun();

    const first = await screen.findByRole("article", { name: "Steg 1: Sammanfatta" });
    const files = await within(first).findByRole("list", {
      name: messages.flow_runs_step_input_files
    });
    expect(within(files).getByText("underlag.pdf")).toBeTruthy();
    // The type as a tag beside the name; a file the core did not name keeps none.
    expect(within(files).getByText("pdf")).toBeTruthy();
    expect(within(files).getByText("Fil 2")).toBeTruthy();
    expect(within(files).getByRole("button", { name: "Ladda ner underlag.pdf" })).toBeTruthy();
    expect(within(files).getByRole("button", { name: "Ladda ner fil 2" })).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("says up front that only the one who started a failed run can run it again", async () => {
    answerRun(
      makeRunSummary({
        status: "failed",
        started_by: {
          principal_type: "user",
          id: "user-2",
          display_name: "Erik Berg",
          email: "erik.berg@example.se"
        }
      })
    );
    const { container } = renderRun();

    expect(
      await screen.findByText(messages.flow_runs_retry_starter_only.replace("{name}", "Erik Berg"))
    ).toBeTruthy();
    expect(screen.getByText("Startad av Erik Berg")).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("does not offer a retry of a run of an earlier version, and says why", async () => {
    answerRun(makeRunSummary({ status: "failed", flow_version: 2 }));
    renderRun();
    expect(await screen.findByText(messages.flow_runs_retry_version_changed)).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
  });

  it("says the result is on its way to the receiver when every step is done and a delivery is pending", async () => {
    const running = makeRunSummary({ status: "running", finished_at: null });
    const delivery = (attempts: number) => ({
      id: "delivery-1",
      step_id: "step-2",
      step_order: 2,
      attempt_no: 1,
      delivery_status: "pending" as const,
      delivery_attempts: attempts,
      next_delivery_at: attempts > 0 ? "2026-10-21T08:05:00Z" : null,
      created_at: "2026-10-21T08:01:00Z",
      updated_at: "2026-10-21T08:01:00Z",
      state: attempts > 0 ? ("retry_scheduled" as const) : ("sending" as const)
    });
    // An attempt being sent is counted, and it is still being sent, not tried again.
    const sending = { ...delivery(1), next_delivery_at: null, state: "sending" as const };
    answerRun(
      { ...running, result_delivery: sending },
      makeRunDetail({ ...running, result: null, webhook_deliveries: [sending] })
    );
    renderRun();

    expect(
      await screen.findByText(`· ${messages.flow_run_progress_delivery_summary}`)
    ).toBeTruthy();
    expect(screen.getByText(messages.flow_run_extras_webhook_pending)).toBeTruthy();
    expect(screen.queryByText(`· ${messages.flow_run_progress_pending_summary}`)).toBeNull();
    // The delivery fold is open: it is what the run waits on.
    const deliveries = screen.getByRole("region", {
      name: messages.flow_run_extras_webhook_heading
    });
    expect(
      within(deliveries)
        .getByRole("button", { name: messages.flow_run_extras_webhook_heading })
        .getAttribute("aria-expanded")
    ).toBe("true");

    cleanup();
    answerRun(
      { ...running, result_delivery: delivery(2) },
      makeRunDetail({ ...running, result: null, webhook_deliveries: [delivery(2)] })
    );
    renderRun();
    expect(
      await screen.findByText(`· ${messages.flow_run_progress_delivery_retrying_summary}`)
    ).toBeTruthy();
    // A plain POST keeps its own words.
    expect(screen.getByText(messages.flow_run_extras_webhook_retrying)).toBeTruthy();
    expect(screen.getByText(messages.flow_run_extras_webhook_retry_note)).toBeTruthy();
  });

  it("cancels a running run after asking, and says what the core answered", async () => {
    const running = makeRunSummary({ status: "running", finished_at: null });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    state.routes["POST /api/v1/flows/{id}/runs/{run_id}/cancel/"] = () => ({
      body: makeRunSummary({ status: "cancelled" })
    });
    renderRun();

    fireEvent.click(await screen.findByRole("button", { name: messages.flow_runs_cancel }));
    const dialog = await screen.findByRole("alertdialog", {
      name: messages.flow_runs_cancel_title
    });
    const cancelled = makeRunSummary({ status: "cancelled" });
    answerRun(cancelled, makeRunDetail({ ...cancelled, result: null }));
    fireEvent.click(
      within(dialog).getByRole("button", { name: messages.flow_runs_cancel_confirm })
    );

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_cancel_done)
    );
    expect(calls("POST /api/v1/flows/{id}/runs/{run_id}/cancel/")).toHaveLength(1);
    // The button goes with the run's state; focus moves to the page's heading.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: messages.flow_runs_cancel })).toBeNull()
    );
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }))
    );
  });

  it("reads the whole run again when asked while it moves, and says so", async () => {
    const running = makeRunSummary({ status: "running", finished_at: null });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    answerEvidence();
    renderRun();
    fireEvent.click(
      await screen.findByRole("button", { name: messages.flow_run_extras_trace_show })
    );
    await screen.findByRole("button", { name: messages.flow_run_extras_debug_copy });
    expect(calls(DETAIL)).toHaveLength(1);
    expect(calls(EVIDENCE)).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));

    await waitFor(() =>
      expect(state.announce).toHaveBeenCalledWith(messages.flow_run_more_refreshed)
    );
    // A poll can come in between; the audited reads are read once more, on the click alone.
    expect(calls(STATUS).length).toBeGreaterThanOrEqual(2);
    expect(calls(DETAIL)).toHaveLength(2);
    expect(calls(STEPS)).toHaveLength(2);
    expect(calls(EVIDENCE)).toHaveLength(2);
  });

  it("offers no refresh of a finished run, unless a read of it failed", async () => {
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    expect(screen.queryByRole("button", { name: messages.flow_run_more_refresh })).toBeNull();
    cleanup();

    answerRun(makeRunSummary());
    state.routes[DETAIL] = () => ({ status: 500, body: { message: "Down", code: "internal" } });
    renderRun();
    expect(await screen.findByText(messages.flow_runs_detail_failed)).toBeTruthy();
    expect(screen.getByRole("button", { name: messages.flow_run_more_refresh })).toBeTruthy();
  });

  it("offers the knowledge only when a step of the run was set up to search it", async () => {
    answerRun(makeRunSummary());
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1, { input_payload_json: { rag: { status: "skipped_no_knowledge" } } }),
        makeRunStep(2)
      ]
    });
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    expect(screen.queryByRole("button", { name: messages.flow_runs_knowledge_heading })).toBeNull();
    cleanup();

    for (const rag of [{ status: "no_chunks" }, { execution_mode: "map" }]) {
      answerRun(makeRunSummary());
      state.routes[STEPS] = () => ({
        body: [makeRunStep(1), makeRunStep(2, { input_payload_json: { rag } })]
      });
      renderRun();
      await screen.findByText("Beslutet är fattat.");
      expect(
        screen.getByRole("button", { name: messages.flow_runs_knowledge_heading })
      ).toBeTruthy();
      cleanup();
    }
  });

  it("copies the run's id and trace id for support", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    // Shown short beside the status, and whole in what the info button says.
    expect(screen.getAllByText("trace-1")).toHaveLength(2);

    fireEvent.click(
      screen.getByRole("button", {
        name: messages.chat_debug_copy_value.replace("{label}", messages.flow_run_more_trace_id)
      })
    );
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("trace-1"));
    fireEvent.click(
      screen.getByRole("button", {
        name: messages.chat_debug_copy_value.replace("{label}", messages.flow_run_more_run_id)
      })
    );
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("run-1"));
  });

  it("says what the run used beside its status, and keeps its ids, short, with the evidence", async () => {
    const summary = makeRunSummary({ id: "3f2a8c1d-7e4b-4c1a-9a0e-5b6c7d8e9f01" });
    answerRun(
      summary,
      makeRunDetail({
        ...summary,
        transcription_usage: { audio_seconds: 125, completeness: "incomplete" }
      })
    );
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    const result = screen.getByRole("heading", {
      level: 2,
      name: messages.flow_runs_result_heading
    });
    const above = (node: Node) =>
      Boolean(node.compareDocumentPosition(result) & Node.DOCUMENT_POSITION_FOLLOWING);
    for (const text of [/^1\s500 token$/, /^Ljud: 2 min 5 s \(ofullständigt\)$/]) {
      expect(above(screen.getByText(text))).toBe(true);
    }
    const evidence = screen.getByRole("button", { name: messages.flow_run_extras_trace_heading });
    expect(evidence.getAttribute("aria-expanded")).toBe("false");
    expect(above(evidence)).toBe(false);
    expect(within(evidence.closest("section")!).getByText("3f2a8c1d…")).toBeTruthy();
  });

  it("explains what the run id and the trace id are for", async () => {
    answerRun(makeRunSummary());
    const { container } = renderRun();
    await screen.findByText("Beslutet är fattat.");

    for (const [label, hint] of [
      [messages.flow_run_more_run_id, messages.flow_run_more_run_id_hint],
      [messages.flow_run_more_trace_id, messages.flow_run_more_trace_id_hint]
    ] as const) {
      const about = screen.getByRole("button", {
        name: messages.chat_debug_value_about.replace("{label}", label)
      });
      fireEvent.focus(about);
      expect(await screen.findByText(hint)).toBeTruthy();
      fireEvent.blur(about);
    }
    await expectNoAxeViolations(container);
  });

  it("offers every other file the run made beside its result", async () => {
    const summary = makeRunSummary();
    answerRun(
      summary,
      makeRunDetail({
        ...summary,
        result: { kind: "inline_text", text: "Beslutet är fattat." },
        result_files: [makeResultFile({ file_id: "file-7", name: "underlag.docx" })]
      })
    );
    const { container } = renderRun();
    const files = await screen.findByRole("list", { name: messages.flow_run_more_other_files });
    expect(within(files).getByText("underlag.docx")).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  it("says why a file of the run cannot be downloaded, with the error id for support", async () => {
    const error = vi.spyOn(toast, "error");
    onTestFinished(() => error.mockRestore());
    const summary = makeRunSummary();
    answerRun(
      summary,
      makeRunDetail({
        ...summary,
        result: { kind: "inline_text", text: "Beslutet är fattat." },
        result_files: [makeResultFile({ file_id: "file-7", name: "underlag.docx" })]
      })
    );
    state.routes["POST /api/v1/flows/{id}/runs/{run_id}/artifacts/{file_id}/signed-url/"] = () => ({
      status: 410,
      body: {
        message: "Gone",
        code: "flow_run_artifact_content_unavailable",
        error_id: "err-1"
      }
    });
    renderRun();
    fireEvent.click(await screen.findByRole("button", { name: "Ladda ner underlag.docx" }));

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        messages.flow_error_flow_run_artifact_content_unavailable,
        { description: `${messages.error_id}: err-1` }
      )
    );
  });

  /** The delivery of the step that sends the run's result, as the core says it stands. */
  function resultDelivery(overrides: Partial<NonNullable<RunSummary["result_delivery"]>> = {}) {
    return {
      id: "delivery-1",
      step_id: "step-2",
      step_order: 2,
      attempt_no: 1,
      delivery_status: "pending" as const,
      delivery_attempts: 0,
      next_delivery_at: null,
      delivered_at: null,
      dead_lettered_at: null,
      created_at: "2026-10-21T08:01:07Z",
      updated_at: "2026-10-21T08:01:07Z",
      state: "sending" as const,
      ...overrides
    };
  }

  /** A completed run whose last step sends its result afterwards (the core's step diagnostic). */
  function answerSentAfterRun(delivery: ReturnType<typeof resultDelivery>) {
    const completed = makeRunSummary({ result_delivery: delivery });
    answerRun(
      completed,
      makeRunDetail({
        ...completed,
        result: { kind: "outbound_http", delivery_status: delivery.delivery_status },
        webhook_deliveries: [delivery]
      })
    );
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1),
        makeRunStep(2, {
          output_payload_json: { text: "" },
          diagnostics: [
            { code: "run_result_sent_after_run", message: "Sent after the run.", severity: "info" }
          ]
        })
      ]
    });
  }

  it("follows the result sent after the run through its status alone, in the state the core gives", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    // An attempt being sent is counted: still "Skickas", never a retry.
    answerSentAfterRun(resultDelivery({ delivery_attempts: 1 }));
    const { container } = renderRun();
    const sending = await screen.findByRole("region", {
      name: messages.flow_run_extras_send_heading
    });
    expect(within(sending).getByText(messages.flow_run_extras_send_sending)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_result_sending)).toBeTruthy();
    expect(screen.queryByText(messages.flow_run_extras_webhook_heading)).toBeNull();
    expect(screen.getByText(messages.flow_run_extras_send_retry_note)).toBeTruthy();
    await expectNoAxeViolations(container);
    // The status the page opened with is where the delivery's own reads start: read once.
    expect(calls(STATUS)).toHaveLength(1);
    // Where it stood on arrival is on the screen, not news.
    expect(state.announce).not.toHaveBeenCalled();
    const [details, graphs, steps] = [
      calls(DETAIL).length,
      calls(GRAPH).length,
      calls(STEPS).length
    ];

    // The core plans a new attempt: both rows say when, from the same state.
    const retry = resultDelivery({
      delivery_attempts: 1,
      next_delivery_at: "2026-10-21T08:05:00Z",
      state: "retry_scheduled"
    });
    state.routes[STATUS] = () => ({ body: makeRunSummary({ result_delivery: retry }) });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const retryLabel = await within(sending).findByText(/^Nytt försök kl\. \d{1,2}[:.]\d{2}$/);
    // "kl." and the time stay on one line: a no-break space between them.
    const time = retryLabel.textContent!.replace("Nytt försök kl.\u00a0", "");
    // Text matching folds the no-break space into a space.
    expect(
      screen.getByText(
        messages.flow_runs_result_retry_at.replace("{time}", time).replace(/\u00a0/g, " ")
      )
    ).toBeTruthy();
    // Each move is said aloud as it happens, in the result's own words.
    expect(state.announce).toHaveBeenCalledWith(
      messages.flow_runs_result_retry_at.replace("{time}", time)
    );

    // Delivered: the status says so, and only the minute's check that the run still exists is read
    // after it, never its content.
    const delivered = resultDelivery({
      delivery_status: "delivered",
      delivery_attempts: 2,
      delivered_at: "2026-10-21T08:05:01Z",
      state: "delivered"
    });
    state.routes[STATUS] = () => ({ body: makeRunSummary({ result_delivery: delivered }) });
    await act(() => vi.advanceTimersByTimeAsync(5_100));
    expect(await within(sending).findByText(messages.flow_run_extras_send_delivered)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_result_delivered)).toBeTruthy();
    expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_result_delivered);
    const statuses = calls(STATUS).length;
    await act(() => vi.advanceTimersByTimeAsync(50_000));
    expect(calls(STATUS)).toHaveLength(statuses);
    expect(calls(GRAPH)).toHaveLength(graphs);
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    // The check reads the status and the graph, both content-free.
    expect(calls(STATUS)).toHaveLength(statuses + 1);
    expect(calls(GRAPH)).toHaveLength(graphs + 1);
    expect([calls(DETAIL).length, calls(STEPS).length]).toEqual([details, steps]);
  });

  /** The requests since `from`, per endpoint. */
  function readsSince(from: number) {
    const reads: Record<string, number> = {};
    for (const call of state.stub.calls.slice(from)) {
      const key = `${call.method} ${call.path}`;
      reads[key] = (reads[key] ?? 0) + 1;
    }
    return reads;
  }

  /** The reads of the run itself: past half a minute the page frame reads the flow again too. */
  function runReads(reads: Record<string, number>) {
    return Object.fromEntries(
      Object.entries(reads).filter(([key]) => key.includes("{run_id}") || key === GRAPH)
    );
  }

  /** Closes the page, lets `between` happen, and opens it again `ms` later: the reads it made. */
  async function openAgain(
    rerender: ReturnType<typeof renderRun>["rerender"],
    between: () => void,
    ms = 2_000
  ) {
    rerender(<div />);
    between();
    await act(() => vi.advanceTimersByTimeAsync(ms));
    const from = state.stub.calls.length;
    rerender(
      <Suspense>
        <FlowRunPage flowId="flow-1" runId="run-1" />
      </Suspense>
    );
    const region = await screen.findByRole("region", {
      name: messages.flow_run_extras_send_heading
    });
    await act(() => vi.advanceTimersByTimeAsync(100));
    return { region, reads: readsSince(from) };
  }

  const deadLettered = () =>
    resultDelivery({
      delivery_status: "dead_lettered",
      delivery_attempts: 5,
      dead_lettered_at: "2026-10-21T08:02:00Z",
      updated_at: "2026-10-21T08:02:00Z",
      state: "dead_lettered"
    });

  describe("opened again within half a minute", () => {
    // Given up as the page opened (b), or while it was open (a); sent again while it was closed.
    it.each([
      ["while open", "sending"],
      ["on opening", "dead_lettered"]
    ] as const)(
      "reads the run's status again when its result was given up %s, and follows it once sent again",
      async (_when, first) => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        answerSentAfterRun(first === "sending" ? resultDelivery() : deadLettered());
        const { rerender } = renderRun();
        await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });
        state.routes[STATUS] = () => ({
          body: makeRunSummary({ result_delivery: deadLettered() })
        });
        await act(() => vi.advanceTimersByTimeAsync(5_000));
        expect(
          within(
            screen.getByRole("region", { name: messages.flow_run_extras_send_heading })
          ).getByText(messages.flow_run_extras_send_dead_lettered)
        ).toBeTruthy();

        // Sent again: the same row is pending once more, and its time moves on.
        const { region, reads } = await openAgain(rerender, () => {
          state.routes[STATUS] = () => ({
            body: makeRunSummary({
              result_delivery: resultDelivery({ updated_at: "2026-10-21T08:03:00Z" })
            })
          });
        });
        // The status alone, once: the graph of a finished run is not read again so soon, nor
        // anything audited.
        expect(reads).toEqual({ [STATUS]: 1 });
        expect(within(region).getByText(messages.flow_run_extras_send_sending)).toBeTruthy();

        // The result's status is followed again: one window holds a poll.
        const statuses = calls(STATUS).length;
        await act(() => vi.advanceTimersByTimeAsync(2_100));
        expect(calls(STATUS).length).toBeGreaterThan(statuses);
      }
    );

    it("reads nothing again when its result was delivered", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerSentAfterRun(
        resultDelivery({
          delivery_status: "delivered",
          delivery_attempts: 1,
          delivered_at: "2026-10-21T08:01:09Z",
          state: "delivered"
        })
      );
      const { rerender } = renderRun();
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });
      await act(() => vi.advanceTimersByTimeAsync(5_000));
      const { region, reads } = await openAgain(rerender, () => {});
      expect(reads).toEqual({});
      expect(within(region).getByText(messages.flow_run_extras_send_delivered)).toBeTruthy();
    });

    it("reads a given-up result's status alone when the page opens again just inside half a minute, though the status answers past it", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerSentAfterRun(deadLettered());
      const asked: number[] = [];
      const given = state.routes[STATUS]!;
      state.routes[STATUS] = (init: never) => {
        asked.push(Date.now());
        return given(init);
      };
      const { rerender } = renderRun();
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

      // Opened again 29 s after the last answer; the status, still given up, answers 2 s later.
      rerender(<div />);
      delayAnswers(STATUS, 2_000);
      await act(() => vi.advanceTimersByTimeAsync(asked.at(-1)! + 29_000 - Date.now()));
      const from = state.stub.calls.length;
      rerender(
        <Suspense>
          <FlowRunPage flowId="flow-1" runId="run-1" />
        </Suspense>
      );
      const region = await screen.findByRole("region", {
        name: messages.flow_run_extras_send_heading
      });
      await act(() => vi.advanceTimersByTimeAsync(2_200));

      // Fresh when the read began: the graph stands, whenever the status answers.
      expect(runReads(readsSince(from))).toEqual({ [STATUS]: 1 });
      expect(within(region).getByText(messages.flow_run_extras_send_dead_lettered)).toBeTruthy();
    });
  });

  it("reads the run's status and graph again on a return past half a minute while its result stays given up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerSentAfterRun(
      resultDelivery({
        delivery_status: "dead_lettered",
        delivery_attempts: 5,
        dead_lettered_at: "2026-10-21T08:02:00Z",
        updated_at: "2026-10-21T08:02:00Z",
        state: "dead_lettered"
      })
    );
    renderRun();
    await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });
    const from = state.stub.calls.length;
    await comeBack();
    // The graph says whether speakers are identified, which follows the set-up: read again too.
    const reads = readsSince(from);
    expect([reads[STATUS], reads[GRAPH]]).toEqual([1, 1]);
  });

  // Sent again from elsewhere while the page was closed past half a minute: the new status is the
  // news, and a graph that cannot be read then must not hide it.
  it.each([
    ["being sent, and follows it", resultDelivery({ updated_at: "2026-10-21T08:03:00Z" }), true],
    [
      "sent",
      resultDelivery({
        delivery_status: "delivered",
        delivery_attempts: 6,
        delivered_at: "2026-10-21T08:03:01Z",
        state: "delivered"
      }),
      false
    ]
  ] as const)(
    "shows a given-up result %s when the page opens again past half a minute, from its status alone",
    async (_shown, next, follows) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerSentAfterRun(deadLettered());
      const { rerender } = renderRun();
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

      const { region, reads } = await openAgain(
        rerender,
        () => {
          state.routes[STATUS] = () => ({ body: makeRunSummary({ result_delivery: next }) });
          state.routes[GRAPH] = () => ({ status: 503, body: { message: "Busy" } });
        },
        31_000
      );
      expect(runReads(reads)[GRAPH] ?? 0).toBe(0);
      expect(
        within(region).getByText(
          follows ? messages.flow_run_extras_send_sending : messages.flow_run_extras_send_delivered
        )
      ).toBeTruthy();

      const statuses = calls(STATUS).length;
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      expect(calls(STATUS)).toHaveLength(follows ? statuses + 1 : statuses);
      expect(calls(GRAPH)).toHaveLength(1);
    }
  );

  // Sent again and given up again while the page was closed: the core reuses the row and resets its
  // attempts, so only the time it was given up says so.
  it("shows a result given up again when the page opens again past half a minute, from its status alone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const givenUpAt = (at: string) =>
      resultDelivery({
        delivery_status: "dead_lettered",
        delivery_attempts: 5,
        dead_lettered_at: at,
        updated_at: at,
        state: "dead_lettered"
      });
    answerSentAfterRun(givenUpAt("2026-10-21T15:00:00Z"));
    const { rerender } = renderRun();
    await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

    const { region, reads } = await openAgain(
      rerender,
      () => {
        state.routes[STATUS] = () => ({
          body: makeRunSummary({ result_delivery: givenUpAt("2026-10-21T16:00:00Z") })
        });
        state.routes[GRAPH] = () => ({ status: 503, body: { message: "Busy" } });
      },
      31_000
    );
    expect(runReads(reads)[GRAPH] ?? 0).toBe(0);
    expect(within(region).getByText(messages.flow_run_extras_send_dead_lettered)).toBeTruthy();
    const times = [...region.querySelectorAll("time")].map((time) => time.dateTime);
    expect(times).toContain("2026-10-21T16:00:00.000Z");
    expect(times).not.toContain("2026-10-21T15:00:00.000Z");
  });

  it("offers no refresh of the whole run when a given-up result's status cannot be read on a return", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerSentAfterRun(deadLettered());
    renderRun();
    await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

    state.routes[STATUS] = () => ({ status: 503, body: { message: "Busy" } });
    await comeBack();
    expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_run_more_refresh })).toBeNull();
  });

  it("renders nothing again while a finished run's result answers the same, and reads its status alone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerSentAfterRun(resultDelivery());
    let commits = 0;
    renderRun(undefined, () => (commits += 1));
    await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const [statuses, graphs] = [calls(STATUS).length, calls(GRAPH).length];
    commits = 0;

    for (let poll = 0; poll < 3; poll += 1) await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS)).toHaveLength(statuses + 3);
    expect(calls(GRAPH)).toHaveLength(graphs);
    expect(commits).toBe(0);
  });

  it("paces its polls by what the run shows while it moves, and by its result once it has finished", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const asked: number[] = [];
    /** Answers the status with `body()`, noting when each read was asked. */
    const answerStatus = (body: () => RunSummary) => {
      state.routes[STATUS] = () => {
        asked.push(Date.now());
        return { body: body() };
      };
    };
    const lastGap = () => asked.at(-1)! - asked.at(-2)!;
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    // While it moves, each status carries a result delivery that has moved on: not what the run shows.
    let attempts = 0;
    answerStatus(() => ({
      ...running,
      result_delivery: resultDelivery({ delivery_attempts: (attempts += 1) })
    }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
    await act(() => vi.advanceTimersByTimeAsync(40_000));
    expect(lastGap()).toBeGreaterThan(4_000);

    // Finished, its result on its way and unchanged for a while: the same slower pace.
    answerSentAfterRun(resultDelivery());
    const sending = makeRunSummary({ result_delivery: resultDelivery() });
    answerStatus(() => sending);
    const done = asked.length;
    await act(() => vi.advanceTimersByTimeAsync(40_000));
    // The poll that sees it completed starts the clock over: the next comes 2 s after it.
    const firstGap = asked[done + 1]! - asked[done]!;
    expect(firstGap).toBeGreaterThanOrEqual(2_000);
    expect(firstGap).toBeLessThan(3_000);
    expect(lastGap()).toBeGreaterThan(4_000);

    // The result moves on: the next poll comes 2 s after the one that saw it.
    const seen = asked.length;
    const planned = makeRunSummary({
      result_delivery: resultDelivery({
        delivery_attempts: 1,
        next_delivery_at: "2026-10-21T08:05:00Z",
        state: "retry_scheduled"
      })
    });
    answerStatus(() => planned);
    await act(() => vi.advanceTimersByTimeAsync(8_000));
    expect(asked.length).toBeGreaterThan(seen + 1);
    expect(asked[seen + 1]! - asked[seen]!).toBeLessThan(3_000);
  });

  it("stops following a finished run's result once the run is gone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerSentAfterRun(resultDelivery());
    renderRun();
    await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

    const before = calls(STATUS).length;
    state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    // The poll that finds it gone was made: the quiet below follows it.
    const reads = calls(STATUS).length;
    expect(reads).toBe(before + 1);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(calls(STATUS)).toHaveLength(reads);
    expect(calls(GRAPH)).toHaveLength(1);
  });

  describe("opened again with its result on its way", () => {
    it("reads the run's status once, before the first poll, when the page opens again soon", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerSentAfterRun(resultDelivery());
      const { rerender } = renderRun();
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

      const { region, reads } = await openAgain(rerender, () => {});
      expect(reads).toEqual({ [STATUS]: 1 });
      expect(within(region).getByText(messages.flow_run_extras_send_sending)).toBeTruthy();
    });

    it("reads the run's status once, and nothing else of the run, when the page opens again past half a minute", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerSentAfterRun(resultDelivery());
      const { rerender } = renderRun();
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });

      const { reads } = await openAgain(rerender, () => {}, 31_000);
      expect(runReads(reads)).toEqual({ [STATUS]: 1 });
    });

    // An attempt planned for later is being sent once its time has come: the core says so when
    // the status is read, and the row's time stays the same or moves within the same millisecond.
    it.each([
      ["equal", "2026-10-21T08:03:00.123456Z", "2026-10-21T08:03:00.123456Z"],
      ["a microsecond apart", "2026-10-21T08:03:00.123456Z", "2026-10-21T08:03:00.123457Z"]
    ] as const)(
      "keeps the newer state, being sent, when the page opens again and its status alone is read, with the row's times %s",
      async (_times, plannedAt, sendingAt) => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        const planned = resultDelivery({
          delivery_attempts: 1,
          next_delivery_at: "2026-10-21T08:03:00Z",
          state: "retry_scheduled",
          updated_at: plannedAt
        });
        // Opened while the result was being sent; the next poll finds a new attempt planned.
        answerSentAfterRun(resultDelivery());
        const { rerender } = renderRun();
        await screen.findByRole("region", { name: messages.flow_run_extras_send_heading });
        state.routes[STATUS] = () => ({ body: makeRunSummary({ result_delivery: planned }) });
        await act(() => vi.advanceTimersByTimeAsync(2_100));
        expect(screen.getAllByText(/Nytt försök kl\./).length).toBeGreaterThan(0);

        // Away past the app's half minute; the page opens again, and a read of its graph would
        // answer late.
        rerender(<div />);
        await act(() => vi.advanceTimersByTimeAsync(31_000));
        const release = holdAnswers(GRAPH);
        rerender(
          <Suspense>
            <FlowRunPage flowId="flow-1" runId="run-1" />
          </Suspense>
        );
        const region = await screen.findByRole("region", {
          name: messages.flow_run_extras_send_heading
        });
        await act(() => vi.advanceTimersByTimeAsync(100));

        // The attempt's time has come: the next read of the status says it is being sent.
        state.routes[STATUS] = () => ({
          body: makeRunSummary({
            result_delivery: { ...planned, state: "sending", updated_at: sendingAt }
          })
        });
        await act(() => vi.advanceTimersByTimeAsync(5_100));
        expect(within(region).getByText(messages.flow_run_extras_send_sending)).toBeTruthy();

        // Any late graph answers: the page stays where the newer status put it.
        release();
        await act(() => vi.advanceTimersByTimeAsync(100));
        expect(within(region).getByText(messages.flow_run_extras_send_sending)).toBeTruthy();
        expect(screen.getByText(messages.flow_runs_result_sending)).toBeTruthy();
        expect(screen.queryAllByText(/Nytt försök kl\./)).toHaveLength(0);
      }
    );
  });

  /** Every read of the run that is not its status: the audited detail, steps, graph, transcripts. */
  function otherReads() {
    return [calls(DETAIL).length, calls(STEPS).length, calls(GRAPH).length, transcriptReads()];
  }

  function transcriptReads() {
    return state.stub.calls.filter((call) => call.path.includes("transcript")).length;
  }

  const refreshRetry = () =>
    screen.getByRole("button", {
      name: messages.query_error_retry_named.replace(
        "{section}",
        messages.query_error_refresh_title
      )
    });

  /** The refresh error's retry reads the result's status alone, keeps the error while it fails and clears it once read. */
  async function retryOnlyTheStatus() {
    expect(screen.queryByRole("button", { name: messages.flow_run_more_refresh })).toBeNull();
    // Where the delivery last stood stays on the page.
    expect(screen.getByText(messages.flow_runs_result_sending)).toBeTruthy();
    const statuses = calls(STATUS).length;
    const others = otherReads();

    // Still busy: one status read, nothing else, and the error and the last state stay.
    fireEvent.click(refreshRetry());
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(calls(STATUS)).toHaveLength(statuses + 1);
    expect(screen.getByText(messages.query_error_refresh_title)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_result_sending)).toBeTruthy();
    expect(otherReads()).toEqual(others);
    expect(state.announce).not.toHaveBeenCalledWith(messages.flow_run_more_refreshed);

    // Answered: the error goes, again from the status alone.
    state.routes[STATUS] = () => ({
      body: makeRunSummary({ result_delivery: resultDelivery({ delivery_attempts: 1 }) })
    });
    fireEvent.click(refreshRetry());
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(screen.queryByText(messages.query_error_refresh_title)).toBeNull();
    expect(calls(STATUS)).toHaveLength(statuses + 2);
    expect(otherReads()).toEqual(others);
    expect(screen.getByText(messages.flow_runs_result_sending)).toBeTruthy();
    expect(state.announce).not.toHaveBeenCalledWith(messages.flow_run_more_refreshed);
  }

  const busy = () => ({ status: 503, body: { message: "Busy", code: "service_unavailable" } });

  it("offers no refresh of the whole run while its result is on its way, and retries a failed status read alone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerSentAfterRun(resultDelivery());
    renderRun();
    expect(
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading })
    ).toBeTruthy();
    // The run is finished: reading it again would read the audited detail; its status follows the
    // result on its own.
    expect(screen.queryByRole("button", { name: messages.flow_run_more_refresh })).toBeNull();

    state.routes[STATUS] = busy;
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
    await retryOnlyTheStatus();
  });

  it("says when the result's first own status read failed on a page open while the run completed, and retries it alone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);

    // A poll sees the run complete; every status read after it fails.
    answerSentAfterRun(resultDelivery());
    const completed = state.routes[STATUS]!;
    let answered = false;
    state.routes[STATUS] = (init: never) => {
      if (answered) return busy();
      answered = true;
      return completed(init);
    };
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading })
    ).toBeTruthy();
    // The result is followed on from the status that saw the run complete: not read twice.
    expect(calls(STATUS)).toHaveLength(2);

    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS)).toHaveLength(3);
    expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
    await retryOnlyTheStatus();
  });

  it("uses the words for the result sent after the run as soon as the run completes, before its steps are read again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);

    // The run completes and its result is on its way; the steps are not read yet.
    answerSentAfterRun(resultDelivery());
    const release = holdAnswers(STEPS);
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(
      await screen.findByRole("region", { name: messages.flow_run_extras_send_heading })
    ).toBeTruthy();
    expect(screen.queryByText(messages.flow_run_extras_webhook_heading)).toBeNull();
    expect(screen.queryByText(messages.flow_run_extras_webhook_retry_note)).toBeNull();
    release();

    // Followed on from there: it lands, and the page says so.
    state.routes[STATUS] = () => ({
      body: makeRunSummary({
        result_delivery: resultDelivery({
          delivery_status: "delivered",
          delivery_attempts: 1,
          delivered_at: "2026-10-21T08:01:09Z",
          state: "delivered"
        })
      })
    });
    await act(() => vi.advanceTimersByTimeAsync(6_100));
    expect(await screen.findByText(messages.flow_runs_result_delivered)).toBeTruthy();
    expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_result_delivered);
  });

  it("keeps a run complete when the result sent after it could not be sent", async () => {
    answerSentAfterRun(
      resultDelivery({
        delivery_status: "dead_lettered",
        delivery_attempts: 5,
        dead_lettered_at: "2026-10-21T08:30:00Z",
        state: "dead_lettered"
      })
    );
    renderRun();
    const region = await screen.findByRole("region", {
      name: messages.flow_run_extras_send_heading
    });
    expect(within(region).getByText(messages.flow_run_extras_send_dead_lettered)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_result_not_delivered)).toBeTruthy();
    expect(screen.getAllByText(messages.flow_runs_status_completed).length).toBeGreaterThan(0);
    expect(screen.queryByText(messages.flow_runs_status_failed)).toBeNull();
    expect(screen.queryByText(messages.flow_run_extras_webhook_retry_note)).toBeNull();
    // Nothing more will be tried, so no note says it will.
    expect(screen.queryByText(messages.flow_run_extras_send_retry_note)).toBeNull();
  });

  it("follows a moving run through its status alone, and reads the detail again only when it moved", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
    expect(calls(DETAIL)).toHaveLength(1);

    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS)).toHaveLength(2);
    expect(calls(DETAIL)).toHaveLength(1);

    answerRun(makeRunSummary({ revision: 3 }));
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(calls(DETAIL)).toHaveLength(2);
    expect(state.announce).toHaveBeenCalledWith(
      messages.flow_runs_status_now.replace("{status}", messages.flow_runs_status_completed)
    );

    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(calls(STATUS)).toHaveLength(3);
  });

  it("keeps the chat result hidden after the run page is denied its steps", async () => {
    answerRun(makeRunSummary());
    const queryClient = testQueryClient();
    const flow = makeFlow({ published_version: 3 });
    queryClient.setQueryData(flowKeys.flow(flow.id), flow);
    queryClient.setQueryData(["spaces", "space-1"], makeSpace({}));
    const card = <FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" />;
    const page = (
      <Suspense>
        <FlowRunPage flowId="flow-1" runId="run-1" />
      </Suspense>
    );
    const { rerender } = renderInApp(card, {
      queryClient,
      appContext: testAppContext({ permissions: ["flows_view", "flows_run"] })
    });
    const result = "Beslutet är fattat.";
    await screen.findByText(result);
    expect(calls(STEPS)).toHaveLength(0);

    // Status and detail are fresh. Only the page requests the steps.
    for (const status of [403, 503]) {
      state.routes[STEPS] = () => ({ status, body: { message: "Unavailable" } });
      rerender(page);
      await screen.findByRole("heading", { name: messages.permission_denied });
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      rerender(card);
      expect(screen.queryByText(result)).toBeNull();
      expect(screen.queryByRole("button", { name: messages.copy })).toBeNull();
      expect(screen.getByText(messages.permission_denied)).toBeTruthy();
    }
    expect(calls(STEPS)).toHaveLength(2);
    expect(calls(DETAIL)).toHaveLength(1);

    answerRun(makeRunSummary());
    rerender(page);
    await screen.findByText(result);
    rerender(card);
    expect(screen.getByText(result)).toBeTruthy();
    expect(screen.getByRole("button", { name: messages.copy })).toBeTruthy();
    expect(calls(STEPS)).toHaveLength(3);
  });

  it("follows a moving run from the chat's card to its page without reading it again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    const queryClient = testQueryClient();
    const flow = makeFlow({ published_version: 3 });
    queryClient.setQueryData(flowKeys.flow(flow.id), flow);
    queryClient.setQueryData(["spaces", "space-1"], makeSpace({}));
    const { rerender } = renderInApp(
      <FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" />,
      { queryClient, appContext: testAppContext({ permissions: ["flows_view", "flows_run"] }) }
    );
    await screen.findByText(messages.flow_runs_status_running);
    expect([calls(STATUS).length, calls(GRAPH).length]).toEqual([1, 1]);

    // Its page opens from the card: what the card just read is the page's to start from.
    rerender(
      <Suspense>
        <FlowRunPage flowId="flow-1" runId="run-1" />
      </Suspense>
    );
    await screen.findByText(messages.flow_runs_result_pending);
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect([calls(STATUS).length, calls(GRAPH).length]).toEqual([1, 1]);

    // And follows the run on from there: one status and one graph per poll.
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect([calls(STATUS).length, calls(GRAPH).length]).toEqual([2, 2]);
  });

  // The run's last step and the run itself complete in one commit. A graph read just before it and
  // a status read just after it never show the run completed beside a last step still running, and
  // the graph kept while its result is sent is one read after the run completed.
  it("shows the last step done once the run completed, though a graph was read just before the commit", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    const lastStepRunning = makeRunGraph([
      { order: 1, label: "Sammanfatta", status: "completed" },
      { order: 2, label: "Skriv svar", status: "running" }
    ]);
    const server = { committed: false };
    state.routes[GRAPH] = () => ({ body: server.committed ? graph : lastStepRunning });
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
    const [details, steps] = [calls(DETAIL).length, calls(STEPS).length];

    // From here, the commit lands as a status read is served: after a graph read asked beside it.
    const completed = makeRunSummary({ revision: 3, result_delivery: resultDelivery() });
    state.routes[STATUS] = () => ({ body: server.committed ? completed : running });
    state.routes[DETAIL] = () => ({ body: makeRunDetail(completed) });
    const get = state.stub.client.GET;
    const spy = vi.spyOn(state.stub.client, "GET").mockImplementation((path, init) =>
      `GET ${path}` === STATUS
        ? Promise.resolve().then(() => {
            server.committed = true;
            return get(path, init);
          })
        : get(path, init)
    );
    onTestFinished(() => spy.mockRestore());
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    const stepList = within(screen.getByRole("region", { name: messages.flow_runs_steps_heading }));
    expect(stepList.queryAllByText(messages.flow_runs_step_status_running)).toHaveLength(0);
    expect(stepList.getAllByText(messages.flow_runs_step_status_completed)).toHaveLength(2);
    // The detail and steps once, for the run as it ended: none for a pair in between.
    expect([calls(DETAIL).length, calls(STEPS).length]).toEqual([details + 1, steps + 1]);

    // Its result is on its way: the status alone is followed, the graph never read again.
    const graphs = calls(GRAPH).length;
    const statuses = calls(STATUS).length;
    for (let poll = 0; poll < 3; poll += 1) await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS)).toHaveLength(statuses + 3);
    expect(calls(GRAPH)).toHaveLength(graphs);
    expect(stepList.queryAllByText(messages.flow_runs_step_status_running)).toHaveLength(0);
  });

  // The other way round: a status read just before the commit and a graph read just after it show
  // a running run with every step done, and the detail read for that pair already holds the result.
  // The result follows the header: it shows once a status read says the run finished.
  it("shows the result only once the header shows the run finished, though its detail holds it earlier", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    const completed = makeRunSummary();
    answerRun(
      running,
      makeRunDetail({
        ...completed,
        result_files: [makeResultFile({ file_id: "file-7", name: "underlag.docx" })]
      })
    );
    renderRun();
    await screen.findAllByText(messages.flow_runs_status_running);
    const section = await resultSection();
    expect(section.queryByText("Beslutet är fattat.")).toBeNull();
    expect(section.getByText(messages.flow_runs_result_pending)).toBeTruthy();
    expect(section.queryByRole("button", { name: messages.flow_run_more_copy_output })).toBeNull();
    // The run's other files are listed while it runs, as they always were.
    const earlier = section.getByRole("list", { name: messages.flow_run_more_other_files });
    expect(within(earlier).getByText("underlag.docx")).toBeTruthy();

    // The next status read says the run completed: the result shows with it, from the detail
    // already read, while the detail is read again for the run as it ended.
    state.routes[STATUS] = () => ({ body: completed });
    const release = holdAnswers(DETAIL);
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(DETAIL)).toHaveLength(2);
    expect(screen.getAllByText(messages.flow_runs_status_completed).length).toBeGreaterThan(0);
    expect(screen.queryAllByText(messages.flow_runs_status_running)).toHaveLength(0);
    expect(section.getByText("Beslutet är fattat.")).toBeTruthy();
    expect(section.getByRole("button", { name: messages.flow_run_more_copy_output })).toBeTruthy();
    const files = section.getByRole("list", { name: messages.flow_run_more_other_files });
    expect(within(files).getByText("underlag.docx")).toBeTruthy();
    release();
    await act(() => vi.advanceTimersByTimeAsync(100));
  });

  // The same race for a run that ends failed: the detail already says why while the header says
  // it runs. Why it failed follows the header too.
  it("says why the run failed only once the header shows it failed, though its detail says so earlier", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    const failed = makeRunSummary({ status: "failed" });
    answerRun(
      running,
      makeRunDetail({
        ...failed,
        result: null,
        error: { code: "flow_step_timeout", message: "timed out", details: null, retryable: true }
      } as Partial<RunDetail>)
    );
    state.routes[GRAPH] = () => ({
      body: makeRunGraph([
        { order: 1, label: "Sammanfatta", status: "completed" },
        { order: 2, label: "Skriv svar", status: "failed" }
      ])
    });
    renderRun();
    await screen.findAllByText(messages.flow_runs_status_running);
    await resultSection();
    expect(screen.queryByText(messages.flow_runs_failed_title)).toBeNull();
    expect(screen.queryByText(messages.flow_error_flow_step_timeout)).toBeNull();

    state.routes[STATUS] = () => ({ body: failed });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText(messages.flow_runs_failed_title)).toBeTruthy();
    expect(screen.getByText(messages.flow_error_flow_step_timeout)).toBeTruthy();
    expect(screen.getAllByText(messages.flow_runs_status_failed).length).toBeGreaterThan(0);
    expect(screen.queryAllByText(messages.flow_runs_status_running)).toHaveLength(0);
  });

  // One move of the run changes its status and graph together. Whichever of the two answers last,
  // the audited detail and steps are read again once, for the run as it now is: never once for the
  // new status with the old graph and again for both.
  it.each([
    ["the graph", GRAPH],
    ["the status", STATUS]
  ] as const)(
    "reads the detail and steps again once when the run's status and graph move together, with %s answering last",
    async (_last, late) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
      answerRun(running, makeRunDetail({ ...running, result: null }));
      state.routes[GRAPH] = () => ({
        body: makeRunGraph([
          { order: 1, label: "Sammanfatta", status: "completed" },
          { order: 2, label: "Skriv svar", status: "running" }
        ])
      });
      renderRun();
      await screen.findByText(messages.flow_runs_result_pending);
      const [details, steps] = [calls(DETAIL).length, calls(STEPS).length];

      // The run completes: a new revision and status, and its last step done.
      answerRun(makeRunSummary({ revision: 3 }));
      const release = holdAnswers(late);
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      expect([calls(DETAIL).length, calls(STEPS).length]).toEqual([details, steps]);

      release();
      expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect([calls(DETAIL).length, calls(STEPS).length]).toEqual([details + 1, steps + 1]);
    }
  );

  it("shows why a running step's live text was not used as soon as the graph says so", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    const transcribing = () =>
      makeRunGraph([
        { order: 1, label: "Transkribera", status: "running" },
        { order: 2, label: "Skriv svar", status: null }
      ]);
    const step = makeRunStep(1, {
      status: "running",
      finished_at: null,
      output_payload_json: null
    });
    state.routes[GRAPH] = () => ({ body: transcribing() });
    state.routes[STEPS] = () => ({ body: [step] });
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
    expect(calls(STEPS)).toHaveLength(1);
    expect(screen.queryByText(messages.flow_run_live_fallback_title)).toBeNull();

    // The step's attempt decides while the batch work runs: the statuses and
    // the revision stay the same, only the content-free graph says why.
    const fellBack = transcribing();
    fellBack.nodes[0]!.live_fallback_reason = "duration_mismatch";
    state.routes[GRAPH] = () => ({ body: fellBack });
    state.routes[STEPS] = () => ({
      body: [
        {
          ...step,
          live_fallback_reason: "duration_mismatch",
          transcript_model_name: "KB-Whisper"
        }
      ]
    });
    await act(() => vi.advanceTimersByTimeAsync(2_100));

    expect(await screen.findByText(messages.flow_run_live_fallback_title)).toBeTruthy();
    expect(
      screen.getByText(
        `${messages.flow_run_live_fallback_duration_mismatch} Ljudfilerna transkriberas med KB-Whisper i stället.`
      )
    ).toBeTruthy();
    expect(calls(STEPS)).toHaveLength(2);

    // The steps are read once for it, not on every poll.
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS).length).toBeGreaterThan(2);
    expect(calls(STEPS)).toHaveLength(2);
  });

  describe("a run that is not there", () => {
    const goneShown = async () => {
      expect(
        await screen.findByRole("heading", { level: 1, name: messages.flow_run_gone_title })
      ).toBeTruthy();
      expect(screen.getByText(messages.flow_run_gone_description)).toBeTruthy();
      expect(
        screen.getByRole("link", { name: messages.flow_run_gone_back }).getAttribute("href")
      ).toContain("/flows/flow-1?tab=runs");
      // Nothing to read again: no retry, no refresh, and no error code.
      expect(screen.queryByRole("button", { name: /Försök igen/ })).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flow_run_more_refresh })).toBeNull();
      expect(screen.queryByText(messages.flow_runs_run_failed_to_load)).toBeNull();
      expect(screen.queryByText(messages.query_error_refresh_title)).toBeNull();
    };

    it("says it does not exist or was removed when its read answers 404", async () => {
      answerRun(makeRunSummary());
      state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
      renderRun();
      await goneShown();
    });

    it("says so when the run is removed while the page is open", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
      answerRun(running, makeRunDetail({ ...running, result: null }));
      renderRun();
      await screen.findByText(messages.flow_runs_result_pending);

      state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      await goneShown();
      expect(screen.queryByText(messages.flow_runs_result_pending)).toBeNull();
    });

    it("says so when a finished run is removed while the page is open, without reading its content again", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerRun(makeRunSummary());
      renderRun();
      await resultSection();
      const [details, steps] = [calls(DETAIL).length, calls(STEPS).length];

      state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
      await act(() => vi.advanceTimersByTimeAsync(61_000));
      await goneShown();
      expect(screen.queryByRole("heading", { name: messages.flow_runs_result_heading })).toBeNull();
      expect(calls(DETAIL)).toHaveLength(details);
      expect(calls(STEPS)).toHaveLength(steps);
    });

    it("puts the focus on the message when the run is removed under it", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
      answerRun(running, makeRunDetail({ ...running, result: null }));
      renderRun();
      const refresh = await screen.findByRole("button", { name: messages.flow_run_more_refresh });
      refresh.focus();

      state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      const title = await screen.findByRole("heading", {
        level: 1,
        name: messages.flow_run_gone_title
      });
      // On the message itself, not left on the page.
      await waitFor(() => {
        expect(document.activeElement).not.toBe(document.body);
        expect(document.activeElement?.contains(title)).toBe(true);
      });
    });

    it("keeps the error and its retry for any other failure", async () => {
      answerRun(makeRunSummary());
      state.routes[STATUS] = () => ({ status: 500, body: { message: "Broken" } });
      renderRun();
      expect(await screen.findByText(messages.flow_runs_run_failed_to_load)).toBeTruthy();
      expect(screen.getByRole("button", { name: /Försök igen/ })).toBeTruthy();
      expect(screen.queryByText(messages.flow_run_gone_title)).toBeNull();
    });
  });

  it("stops following a moving run once it is gone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);

    state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const reads = calls(STATUS).length;
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(calls(STATUS)).toHaveLength(reads);
  });

  it("refreshes steps and open evidence only when retention changes a finished run's files", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    function answerFiles(ids: string[]) {
      answerRun(makeRunSummary({ input_files_revision: ids.join("-") || "empty" }));
      state.routes[STEPS] = () => ({
        body: [
          makeRunStep(1, {
            runtime_input_file_ids: ids,
            runtime_input_files: ids.map((file_id) => ({
              file_id,
              name: file_id + ".pdf",
              mimetype: "application/pdf"
            })),
            runtime_input_file_removal_status:
              ids.length === 2 ? "none" : ids.length ? "partial" : "complete",
            runtime_input_files_removed_at: ids.length === 2 ? null : "2026-12-07T08:30:00Z"
          }),
          makeRunStep(2)
        ]
      });
    }
    answerFiles(["first", "second"]);
    answerEvidence();
    renderRun();
    await screen.findByText("first.pdf");
    fireEvent.click(
      await screen.findByRole("button", { name: messages.flow_run_extras_trace_show })
    );
    await screen.findByRole("button", { name: messages.flow_run_extras_debug_copy });

    answerFiles(["second"]);
    await act(() => vi.advanceTimersByTimeAsync(61_000));
    await screen.findByText(/^Gallringen av filerna började/);
    expect(screen.queryByText("first.pdf")).toBeNull();
    expect(screen.getByText("second.pdf")).toBeTruthy();
    expect(calls(EVIDENCE)).toHaveLength(2);

    answerFiles([]);
    await act(() => vi.advanceTimersByTimeAsync(61_000));
    await screen.findByText(/^Alla filer har tagits bort/);
    expect(screen.queryByText("second.pdf")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(61_000));
    expect(calls(STEPS)).toHaveLength(3);
    expect(calls(EVIDENCE)).toHaveLength(3);
    expect(calls(DETAIL)).toHaveLength(1);
  });

  it("refreshes a waiting run's files without restarting the review", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const waiting = makeRunSummary({
      status: "awaiting_review",
      finished_at: null,
      input_files_revision: "before"
    });
    answerRun(waiting);
    state.routes[REVIEW] = () => ({ body: makeCheckpoint() });
    renderRun(["flows_view", "flows_manage"]);
    await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
    state.routes[STATUS] = () => ({ body: { ...waiting, input_files_revision: "after" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STEPS)).toHaveLength(2);
    expect(calls(REVIEW)).toHaveLength(1);
    expect(calls(DETAIL)).toHaveLength(1);
    expect(calls(EVIDENCE)).toHaveLength(0);
  });

  it("reads the trace once more when the run it was read from ends, and keeps it from then on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    answerEvidence();
    renderRun();
    fireEvent.click(
      await screen.findByRole("button", { name: messages.flow_run_extras_trace_show })
    );
    await screen.findByRole("button", { name: messages.flow_run_extras_debug_copy });
    expect(calls(EVIDENCE)).toHaveLength(1);

    answerRun(makeRunSummary({ revision: 3 }));
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    await waitFor(() => expect(calls(EVIDENCE)).toHaveLength(2));

    await comeBack();
    expect(calls(EVIDENCE)).toHaveLength(2);
  });

  it("offers to send a queued run again the moment its dispatch is due, without reading it again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const queued = makeRunSummary({
      status: "queued",
      started_at: null,
      finished_at: null,
      dispatch_next_attempt_at: new Date(Date.now() + 1_000).toISOString()
    });
    answerRun(queued, makeRunDetail({ ...queued, result: null }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
    expect(screen.queryByRole("button", { name: messages.flow_runs_redispatch })).toBeNull();
    const reads = calls(STATUS).length;

    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(screen.getByRole("button", { name: messages.flow_runs_redispatch })).toBeTruthy();
    expect(calls(STATUS)).toHaveLength(reads);
  });

  it("says why a queued run has not started while its header shows it queued", async () => {
    const queued = makeRunSummary({
      status: "queued",
      started_at: null,
      finished_at: null,
      dispatch_last_error: {
        code: "flow_dispatch_failed",
        kind: "execution_backend_failure",
        message: "dispatch failed",
        retryable: true
      }
    });
    answerRun(queued, makeRunDetail({ ...queued, result: null }));
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
    expect(screen.getByText(messages.flow_runs_dispatch_problem_title)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_dispatch_retrying)).toBeTruthy();
  });

  it("renders nothing again while the run's polls answer the same, and renders what moved or failed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const queued = makeRunSummary({ status: "queued", started_at: null, finished_at: null });
    answerRun(queued, makeRunDetail({ ...queued, result: null }));
    let commits = 0;
    renderRun(undefined, () => (commits += 1));
    await screen.findByText(messages.flow_runs_result_pending);
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const reads = calls(STATUS).length;
    commits = 0;

    for (let poll = 0; poll < 3; poll += 1) await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS)).toHaveLength(reads + 3);
    expect(commits).toBe(0);

    // A count the signature does not carry still reaches the page.
    const counted = makeRunGraph([
      { order: 1, label: "Sammanfatta", status: "completed" },
      { order: 2, label: "Skriv svar", status: "completed" }
    ]);
    counted.nodes[0]!.num_tokens_input = 42;
    state.routes[GRAPH] = () => ({ body: counted });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(commits).toBeGreaterThan(0);
    expect(calls(DETAIL)).toHaveLength(1);

    // A poll that failed keeps the run on the page, under a refresh error.
    state.routes[STATUS] = () => ({
      status: 503,
      body: { message: "Busy", code: "service_unavailable" }
    });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
    expect(screen.getByText(messages.flow_runs_result_pending)).toBeTruthy();
    expect(screen.queryByText(messages.flow_runs_run_failed_to_load)).toBeNull();
  });

  it("renders nothing again while the polls answer the same after a first read that was retried", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const queued = makeRunSummary({ status: "queued", started_at: null, finished_at: null });
    answerRun(queued, makeRunDetail({ ...queued, result: null }));
    let failures = 1;
    state.routes[STATUS] = () =>
      failures-- > 0
        ? { status: 503, body: { message: "Busy", code: "service_unavailable" } }
        : { body: queued };
    let commits = 0;
    renderRun(undefined, () => (commits += 1), { retry: 1, retryDelay: 1_000 });
    await act(() => vi.advanceTimersByTimeAsync(1_100));
    await screen.findByText(messages.flow_runs_result_pending);
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const reads = calls(STATUS).length;
    commits = 0;

    for (let poll = 0; poll < 3; poll += 1) await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(calls(STATUS)).toHaveLength(reads + 3);
    expect(commits).toBe(0);
  });

  it("shows the run once its first reads are in, not piece by piece as they arrive", async () => {
    answerRun(makeRunSummary());
    const release = holdAnswers(DETAIL);
    renderRun();
    // The status, graph and steps have answered; the detail they unlocked has not.
    await waitFor(() => expect(calls(DETAIL)).toHaveLength(1));
    await act(async () => {});
    expect(screen.getByText(messages.flow_runs_run_loading)).toBeTruthy();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByText("Startad av Anna Lind")).toBeNull();
    expect(screen.queryByRole("heading", { name: messages.flow_runs_result_heading })).toBeNull();

    await act(async () => release());
    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 })).toBeTruthy();
    expect(screen.getByText("Startad av Anna Lind")).toBeTruthy();
    expect(screen.queryByText(messages.flow_runs_run_loading)).toBeNull();
  });

  it("shows the run although it moves on faster than its detail is read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let revision = 1;
    const running = () => makeRunSummary({ status: "running", finished_at: null, revision });
    answerRun(running(), makeRunDetail({ ...running(), result: null }));
    // Every poll finds the run one revision further, and the detail takes longer than a poll.
    state.routes[STATUS] = () => ({ body: running() });
    state.routes[DETAIL] = () => ({ body: makeRunDetail({ ...running(), result: null }) });
    delayAnswers(DETAIL, 3_000);
    renderRun();
    await waitFor(() => expect(calls(STATUS)).toHaveLength(1));

    for (let poll = 0; poll < 4; poll++) {
      revision += 1;
      await act(() => vi.advanceTimersByTimeAsync(2_100));
    }
    expect(screen.queryByText(messages.flow_runs_run_loading)).toBeNull();
    expect(screen.getByRole("heading", { level: 1 })).toBeTruthy();
  });

  it("opens with the review in place when the run moves into review while it loads", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    delayAnswers(DETAIL, 3_000);
    renderRun(["flows_view", "flows_manage"]);
    await waitFor(() => expect(calls(STATUS)).toHaveLength(1));

    const waiting = makeRunSummary({ status: "awaiting_review", finished_at: null, revision: 3 });
    answerRun(waiting, makeRunDetail({ ...waiting, result: null }));
    state.routes[REVIEW] = () => ({ body: makeCheckpoint() });
    await act(() => vi.advanceTimersByTimeAsync(5_000));

    expect(await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" })).toBeTruthy();
    // The review read is the page's own, not asked again once the page shows.
    expect(calls(REVIEW)).toHaveLength(1);
  });

  it("shows the run with its error when the detail cannot be read", async () => {
    answerRun(makeRunSummary());
    state.routes[DETAIL] = () => ({ status: 500, body: { message: "Down", code: "internal" } });
    renderRun();
    expect(await screen.findByText(messages.flow_runs_detail_failed)).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 })).toBeTruthy();
    expect(screen.getByText("Startad av Anna Lind")).toBeTruthy();
  });

  it("shows the run while a detail that failed is retried, not after the backoff", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerRun(makeRunSummary());
    state.routes[DETAIL] = () => ({ status: 503, body: { message: "Down", code: "unavailable" } });
    renderRun(undefined, undefined, { retry: 3, retryDelay: 60_000 });

    expect(await screen.findByRole("heading", { level: 1 })).toBeTruthy();
    expect(screen.getByText("Startad av Anna Lind")).toBeTruthy();
    expect(calls(DETAIL)).toHaveLength(1);
  });

  it("keeps the detail and steps on the page when reading them again after the run moved fails, and retries them", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(
      running,
      makeRunDetail({ ...running, result: { kind: "inline_text", text: "Ett första utkast." } })
    );
    renderRun();
    // Its result shows once its status says it finished, below.
    expect(await screen.findByText(messages.flow_runs_result_pending)).toBeTruthy();
    expect(screen.getByRole("article", { name: "Steg 1: Sammanfatta" })).toBeTruthy();

    // The run moved on; its detail and steps cannot be read again.
    const moved = makeRunSummary({ revision: 3 });
    answerRun(moved);
    const busy = () => ({ status: 503, body: { message: "Busy", code: "service_unavailable" } });
    state.routes[DETAIL] = busy;
    state.routes[STEPS] = busy;
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    await waitFor(() => expect(calls(STEPS)).toHaveLength(2));
    expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
    expect(screen.getByText("Ett första utkast.")).toBeTruthy();
    expect(screen.getByRole("article", { name: "Steg 1: Sammanfatta" })).toBeTruthy();
    expect(screen.queryByText(messages.flow_runs_detail_failed)).toBeNull();
    expect(screen.queryByText(messages.flow_runs_steps_failed)).toBeNull();

    // A retry that answers shows the run as it is now; while it is out, its button stays.
    answerRun(moved);
    const release = holdAnswers(DETAIL);
    const retry = screen.getByRole("button", {
      name: messages.query_error_retry_named.replace(
        "{section}",
        messages.query_error_refresh_title
      )
    });
    fireEvent.click(retry);
    await waitFor(() => expect(calls(DETAIL)).toHaveLength(3));
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(retry.isConnected).toBe(true);
    expect(screen.getByText("Ett första utkast.")).toBeTruthy();
    await act(async () => release());
    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(screen.queryByText("Ett första utkast.")).toBeNull();
    expect(screen.queryByText(messages.query_error_refresh_title)).toBeNull();
    expect(calls(DETAIL)).toHaveLength(3);
    expect(calls(STEPS)).toHaveLength(3);
  });

  it("stays on the run while the review it moved into loads", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun(["flows_view", "flows_manage"]);
    await screen.findByText(messages.flow_runs_result_pending);
    const heading = screen.getByRole("heading", { level: 1 });

    const release = holdAnswers(REVIEW);
    const waiting = makeRunSummary({ status: "awaiting_review", finished_at: null, revision: 3 });
    answerRun(waiting, makeRunDetail({ ...waiting, result: null }));
    state.routes[REVIEW] = () => ({ body: makeCheckpoint() });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    await waitFor(() => expect(calls(REVIEW)).toHaveLength(1));
    expect(screen.getByRole("heading", { level: 1 })).toBe(heading);
    expect(screen.getByText(messages.flow_runs_status_awaiting_review)).toBeTruthy();
    expect(screen.queryByText(messages.flow_runs_run_loading)).toBeNull();

    await act(async () => release());
    expect(await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" })).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 })).toBe(heading);
  });

  describe("review", () => {
    function answerReview(checkpoint = makeCheckpoint()) {
      const waiting = makeRunSummary({ status: "awaiting_review", finished_at: null });
      answerRun(waiting, makeRunDetail({ ...waiting, result: null }));
      state.routes[REVIEW] = () => ({ body: checkpoint });
    }

    it("blocks lossy numeric fields and duplicate JSON keys before saving or approving", async () => {
      answerReview(
        makeCheckpoint({
          output_type: "json",
          output_contract: {
            type: "object",
            properties: { row: { type: "object", properties: { id: { type: "integer" } } } }
          },
          current_payload_json: { structured: { row: { id: 1 } } }
        })
      );
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByRole<HTMLInputElement>("textbox", { name: "Id" });
      fireEvent.change(field, { target: { value: "9007199254740993" } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_save }));
      expect(document.activeElement).toBe(field);
      expect(field.value).toBe("9007199254740993");
      expect(field.getAttribute("aria-invalid")).toBe("true");
      fireEvent.change(field, { target: { value: "42" } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_review_show_json }));
      const json = screen.getByRole<HTMLTextAreaElement>("textbox", {
        name: messages.flow_run_review_json_payload
      });
      expect(JSON.parse(json.value)).toEqual({ row: { id: 42 } });
      const duplicate = '{"row":{"approved":false,"approved":true}}';
      fireEvent.change(json, { target: { value: duplicate } });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      expect(document.activeElement).toBe(json);
      expect(json.value).toBe(duplicate);
      expect(screen.getByText(messages.flow_runs_review_duplicate)).toBeTruthy();
      expect(
        calls("PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/")
      ).toHaveLength(0);
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);
    });

    it("blocks incomplete JSON and preserves it exactly through a conflicting refresh", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      const checkpoint = makeCheckpoint({
        output_type: "json",
        output_contract: {
          type: "object",
          properties: { punkter: { type: "array", items: { type: "string" } } }
        },
        current_payload_json: { structured: { punkter: ["A"] } },
        original_payload_json: { structured: { punkter: ["A"] } }
      });
      answerReview(checkpoint);
      renderRun(["flows_view", "flows_manage"]);
      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_run_review_show_json })
      );
      const field = screen.getByRole("textbox", { name: messages.flow_run_review_json_payload });
      const raw = '  { "punkter": [\n  "B",  ';
      fireEvent.change(field, { target: { value: raw } });
      expect(
        screen.queryByRole("button", { name: messages.flow_run_extras_review_approve_only })
      ).toBeNull();
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await waitFor(() => expect(document.activeElement).toBe(field));
      expect(
        calls("PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/")
      ).toHaveLength(0);
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);

      answerReview({
        ...checkpoint,
        revision: 2,
        state: "edited",
        current_payload_json: { structured: { punkter: ["C"] } }
      });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_runs_review_copy_draft })
      );
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(raw));
    });

    it("keeps a confirmed decision closed across a failed refresh and a return to the run", async () => {
      answerReview();
      const { rerender } = renderRun(["flows_view", "flows_manage"]);
      const approve = await screen.findByRole("button", {
        name: messages.flow_runs_review_approve
      });
      state.routes[REVIEW] = () => ({ status: 503, body: { message: "Later" } });
      state.routes[STATUS] = state.routes[REVIEW]!;
      state.routes[
        "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
      ] = () => ({
        body: {
          checkpoint: makeCheckpoint({ revision: 2, state: "resumed" }),
          run: makeRunSummary()
        }
      });
      fireEvent.click(approve);
      await screen.findByText(messages.query_error_refresh_title);
      expect(screen.queryByRole("group", { name: messages.flow_runs_review_actions })).toBeNull();
      expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();

      rerender(<Suspense />);
      rerender(
        <Suspense>
          <FlowRunPage flowId="flow-1" runId="run-1" />
        </Suspense>
      );
      await screen.findByText(messages.query_error_refresh_title);
      expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();
      expect(screen.queryByRole("group", { name: messages.flow_runs_review_actions })).toBeNull();
      expect(screen.getByText(messages.flow_runs_review_approved)).toBeTruthy();
    });

    it("requires another decision when the saved content differs from what was approved", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Min rättning" } });
      state.routes["PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"] =
        () => ({
          body: makeCheckpoint({
            state: "edited",
            revision: 2,
            current_payload_json: { text: "Annan text" }
          })
        });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await screen.findByDisplayValue("Annan text");
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);
      expect(screen.getByRole("button", { name: messages.flow_runs_review_approve })).toBeTruthy();
    });

    it("never approves a conflicting revision after a lost edit response", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Min rättning" } });
      const patch = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
      state.routes[patch] = () => ({ status: 503, body: { message: "Later" } });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await waitFor(() => expect(calls(patch)).toHaveLength(1));
      answerReview(
        makeCheckpoint({
          state: "edited",
          revision: 3,
          current_payload_json: { text: "Annan text" }
        })
      );
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await screen.findByText(messages.flow_runs_review_conflict_title);
      expect(screen.getByText("Min rättning")).toBeTruthy();
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_approve })).toBeNull();
    });

    it("approves the reviewer's correction and lets the run go on", async () => {
      answerReview();
      state.routes["PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"] =
        () => ({
          body: makeCheckpoint({
            revision: 2,
            state: "edited",
            current_payload_json: { text: "Hej Anna, tack för ditt brev. Vi återkommer." }
          })
        });
      state.routes[
        "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
      ] = () => ({
        body: {
          checkpoint: makeCheckpoint({ revision: 4, state: "resumed" }),
          run: makeRunSummary()
        }
      });
      const { container } = renderRun(["flows_view", "flows_manage"]);

      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      await expectNoAxeViolations(container);
      fireEvent.change(within(panel).getByLabelText(/^Stegets text/), {
        target: { value: "Hej Anna, tack för ditt brev. Vi återkommer." }
      });
      fireEvent.click(
        within(panel).getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );

      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_review_approved)
      );
      const edit = calls(
        "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"
      )[0];
      expect(edit?.init.body).toEqual({
        edited_value: "Hej Anna, tack för ditt brev. Vi återkommer.",
        expected_checkpoint_revision: 1
      });
      const approve = calls(
        "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
      )[0];
      expect(approve?.init.body).toEqual({ expected_checkpoint_revision: 2 });
      expect(
        (approve?.init as { params?: { header?: Record<string, string> } }).params?.header
      ).toEqual({ "Idempotency-Key": "review-approve:checkpoint-1:2" });
    });

    it.each(["same save", "local edit", "newer revision"])(
      "approves only the unchanged save when refresh beats the edit response (%s)",
      async (scenario) => {
        const edit = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
        const approve =
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/";
        const saved = makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Min rättning" }
        });
        answerReview();
        state.routes[edit] = () => ({ body: saved });
        state.routes[approve] = () => ({
          body: {
            checkpoint: makeCheckpoint({ ...saved, revision: 4, state: "resumed" }),
            run: makeRunSummary()
          }
        });
        const release = holdAnswers(edit);
        renderRun(["flows_view", "flows_manage"]);
        const field = await screen.findByLabelText(/^Stegets text/);
        fireEvent.change(field, { target: { value: "Min rättning" } });
        fireEvent.click(
          screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
        );
        await waitFor(() => expect(calls(edit)).toHaveLength(1));

        answerReview({ ...saved, revision: scenario === "newer revision" ? 3 : 2 });
        fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
        await screen.findByRole("button", { name: messages.flow_run_extras_review_approve_only });
        expect(calls(approve)).toHaveLength(0);
        if (scenario === "local edit") {
          fireEvent.change(field, { target: { value: "Ny rättning" } });
        }
        await act(async () => release());

        if (scenario === "same save") {
          await waitFor(() =>
            expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_review_approved)
          );
          expect(calls(approve).map(({ init }) => init.body)).toEqual([
            { expected_checkpoint_revision: 2 }
          ]);
          expect(screen.queryByText(messages.flow_runs_review_check_again)).toBeNull();
        } else {
          await screen.findByText(messages.flow_runs_review_check_again);
          expect(calls(approve)).toHaveLength(0);
          if (scenario === "local edit") {
            expect(screen.getByDisplayValue("Ny rättning")).toBeTruthy();
          }
        }
      }
    );

    it.each([false, true])(
      "retries approval from the saved revision after a lost response (edit again: %s)",
      async (editAgain) => {
        const edit = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
        const approve =
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/";
        answerReview();
        state.routes[edit] = () => ({
          body: makeCheckpoint({
            revision: calls(edit).length + 1,
            state: "edited",
            current_payload_json: { text: calls(edit).length === 1 ? "Hej Anna" : "Hej Bo" }
          })
        });
        state.routes[approve] = () => ({ status: 503, body: { message: "Busy" } });
        renderRun(["flows_view", "flows_manage"]);
        const field = await screen.findByLabelText<HTMLTextAreaElement>(/^Stegets text/);
        fireEvent.change(field, { target: { value: "Hej Anna" } });
        fireEvent.click(
          screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
        );

        expect(
          await screen.findByText(messages.flow_runs_review_approval_unconfirmed)
        ).toBeTruthy();
        await waitFor(() =>
          expect(
            screen
              .getByRole("button", { name: messages.flow_runs_review_approve })
              .getAttribute("aria-busy")
          ).not.toBe("true")
        );
        expect(field.value).toBe("Hej Anna");
        expect(screen.queryByRole("button", { name: messages.flow_runs_review_save })).toBeNull();
        expect(state.announce).not.toHaveBeenCalledWith(messages.flow_runs_review_approved);

        state.routes[approve] = () => ({
          body: {
            checkpoint: makeCheckpoint({ revision: 4, state: "resumed" }),
            run: makeRunSummary()
          }
        });
        if (editAgain) fireEvent.change(field, { target: { value: "Hej Bo" } });
        fireEvent.click(
          screen.getByRole("button", {
            name: editAgain
              ? messages.flow_runs_review_approve_changed
              : messages.flow_runs_review_approve
          })
        );
        await waitFor(() =>
          expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_review_approved)
        );
        expect(calls(edit)).toHaveLength(editAgain ? 2 : 1);
        if (editAgain) {
          expect(calls(edit)[1]?.init.body).toEqual({
            edited_value: "Hej Bo",
            expected_checkpoint_revision: 2
          });
        }
        expect(calls(approve).map(({ init }) => init)).toMatchObject(
          [2, editAgain ? 3 : 2].map((revision) => ({
            body: { expected_checkpoint_revision: revision },
            params: { header: { "Idempotency-Key": `review-approve:checkpoint-1:${revision}` } }
          }))
        );
      }
    );

    it("requires loading another reviewer's edit before approval even without local edits", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      await screen.findByLabelText(/^Stegets text/);
      answerReview(
        makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Annan rättning" }
        })
      );
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await screen.findByText(messages.flow_runs_review_conflict_title);
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_approve })).toBeNull();
      expect(
        screen.queryByRole("button", { name: messages.flow_run_extras_review_approve_only })
      ).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_load_saved }));
      expect(screen.getByLabelText<HTMLTextAreaElement>(/^Stegets text/).value).toBe(
        "Annan rättning"
      );
      expect(screen.getByRole("button", { name: messages.flow_runs_review_approve })).toBeTruthy();
    });

    it("keeps a rejection reason for reconsideration only on the same checkpoint", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const reject = { name: messages.flow_runs_review_reject };
      fireEvent.click(await screen.findByRole("button", reject));
      fireEvent.change(screen.getByLabelText(/^Varför avvisar du/), {
        target: { value: "Fel mottagare" }
      });
      answerReview(
        makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Annan rättning" }
        })
      );
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_runs_review_load_saved })
      );
      fireEvent.click(screen.getByRole("button", reject));
      expect(screen.getByLabelText<HTMLTextAreaElement>(/^Varför avvisar du/).value).toBe(
        "Fel mottagare"
      );

      answerReview(
        makeCheckpoint({ id: "checkpoint-2", current_payload_json: { text: "Nästa svar" } })
      );
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await screen.findByDisplayValue("Nästa svar");
      fireEvent.click(screen.getByRole("button", reject));
      expect(screen.getByLabelText<HTMLTextAreaElement>(/^Varför avvisar du/).value).toBe("");
      expect(
        calls("POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/")
      ).toHaveLength(0);
    });

    it("keeps a local edit separate until the reviewer explicitly loads the new version", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Min rättning" } });
      answerReview(
        makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Annan rättning" }
        })
      );
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      expect(await screen.findByText(messages.flow_runs_review_conflict_title)).toBeTruthy();
      expect(screen.getByText("Min rättning")).toBeTruthy();
      expect(screen.queryByRole("group", { name: messages.flow_runs_review_actions })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_copy_draft }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith("Min rättning"));
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_load_saved }));
      expect(screen.getByLabelText<HTMLTextAreaElement>(/^Stegets text/).value).toBe(
        "Annan rättning"
      );
      expect(document.activeElement).toBe(screen.getByLabelText(/^Stegets text/));
      expect(screen.getByRole("button", { name: messages.flow_runs_review_approve })).toBeTruthy();
    });

    it("adopts a separate save immediately even if the follow-up read is older", async () => {
      answerReview();
      const edit = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
      state.routes[edit] = () => ({
        body: makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Sparad version" }
        })
      });
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Sparad version " } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_save }));
      await waitFor(() => expect(calls(REVIEW)).toHaveLength(2));
      await waitFor(() => expect(field.value).toBe("Sparad version"));
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_save })).toBeNull();
      expect(screen.queryByText(messages.flow_runs_review_conflict_title)).toBeNull();
    });

    it("keeps an undo to the original text made while the correction is being saved", async () => {
      answerReview();
      const edit = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
      const saved = makeCheckpoint({
        revision: 2,
        state: "edited",
        current_payload_json: { text: "Min rättning" }
      });
      state.routes[edit] = () => ({ body: saved });
      const release = holdAnswers(edit);
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(/^Stegets text/);
      const original = field.value;
      fireEvent.change(field, { target: { value: "Min rättning" } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_save }));
      await waitFor(() => expect(calls(edit)).toHaveLength(1));
      expect(calls(edit)[0]?.init.body).toEqual({
        edited_value: "Min rättning",
        expected_checkpoint_revision: 1
      });
      expect(field.disabled || field.readOnly).toBe(false);
      fireEvent.change(field, { target: { value: original } });
      answerReview(saved);
      await act(async () => release());

      await screen.findByRole("button", { name: messages.flow_runs_review_save });
      expect(screen.getByLabelText<HTMLTextAreaElement>(/^Stegets text/).value).toBe(original);
      expect(screen.queryByText(messages.flow_runs_review_conflict_title)).toBeNull();
    });

    it("keeps a copy without offering to approve a correction after someone else approves", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Min rättning" } });
      answerReview(makeCheckpoint({ revision: 2, state: "approved" }));
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      expect(
        await screen.findByRole("button", { name: messages.flow_runs_review_resume })
      ).toBeTruthy();
      expect(screen.getByDisplayValue<HTMLTextAreaElement>("Min rättning").readOnly).toBe(true);
      expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();
      expect(screen.queryByText(messages.flow_runs_review_conflict_title)).toBeNull();
      expect(
        screen.getByRole("button", { name: messages.flow_runs_review_copy_draft })
      ).toBeTruthy();
    });

    it("keeps each closed review's exact text without switching the selected copy", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      const step = (order: number) =>
        makeCheckpoint({
          id: `checkpoint-${order}`,
          step_order: order,
          step_label: `Underlag ${order}`,
          current_payload_json: { text: `Svar ${order}` }
        });
      answerReview(step(1));
      const { queryClient, container } = renderRun(["flows_view", "flows_manage"]);
      const close = async (order: number, value: string) => {
        fireEvent.change(await screen.findByDisplayValue(`Svar ${order}`), { target: { value } });
        answerReview(step(order + 1));
        await act(() =>
          queryClient.invalidateQueries({ queryKey: runKeys.reviews("flow-1", "run-1") })
        );
        await screen.findByDisplayValue(`Svar ${order + 1}`);
      };
      const first = "  Första raden\nBehåll mellanrum  ";
      const second = "Andra raden\n  Behåll också denna";
      (await screen.findByDisplayValue("Svar 1")).focus();
      await close(1, first);
      expect(document.activeElement).toBe(
        screen.getByRole("heading", { name: "Granska steg 2: Underlag 2" })
      );
      const copy = screen.getByRole("button", { name: messages.flow_runs_review_copy_draft });
      copy.focus();
      await close(2, second);
      expect(document.activeElement).toBe(copy);
      expect(screen.getByRole("button", { name: "Kopiera texten för steg 1" })).toBe(copy);
      expect(screen.getByRole("button", { name: "Godkänn steg 3 och fortsätt" })).toBeTruthy();
      await expectNoAxeViolations(container);
      fireEvent.click(copy);
      await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(first));
      const select = screen.getByRole("combobox", { name: messages.flow_runs_review_copy_select });
      fireEvent.click(select);
      fireEvent.click(await screen.findByRole("option", { name: "Steg 2: Underlag 2" }));
      await close(3, "Tredje rättningen");
      expect(screen.getByLabelText<HTMLTextAreaElement>("Din ändring för steg 2").value).toBe(
        second
      );
      fireEvent.click(screen.getByRole("button", { name: "Kopiera texten för steg 2" }));
      await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(second));
      fireEvent.click(select);
      fireEvent.click(await screen.findByRole("option", { name: "Steg 3: Underlag 3" }));
      expect(screen.getByDisplayValue("Tredje rättningen")).toBeTruthy();
    });

    it("keeps distinct corrections if the same checkpoint returns after a missing read", async () => {
      const checkpoint = makeCheckpoint({ attempt_no: 2 });
      answerReview(checkpoint);
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      const read = async (value: typeof checkpoint | null) => {
        state.routes[REVIEW] = () => ({ body: value });
        await act(() =>
          queryClient.invalidateQueries({ queryKey: runKeys.reviews("flow-1", "run-1") })
        );
      };
      for (const text of ["Uppgift A", "Uppgift B"]) {
        await read(checkpoint);
        fireEvent.change(await screen.findByLabelText(/^Stegets text/), {
          target: { value: text }
        });
        await read(null);
        await screen.findByDisplayValue("Uppgift A");
      }
      const select = await screen.findByRole("combobox", {
        name: messages.flow_runs_review_copy_select
      });
      expect(select.closest('[role="alert"]')).toBeNull();
      fireEvent.click(select);
      fireEvent.click(
        await screen.findByRole("option", { name: "Steg 2: Skriv svar, försök 2, kopia 2" })
      );
      expect(
        screen.getByLabelText<HTMLTextAreaElement>("Din ändring för steg 2, försök 2, kopia 2")
          .value
      ).toBe("Uppgift B");
      expect(
        screen.getByRole("button", { name: "Kopiera texten för steg 2, försök 2, kopia 2" })
      ).toBeTruthy();
    });

    it("keeps the previous review's local copy when the next review fails to load", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      answerReview();
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Min rättning" } });
      const queryKey = runKeys.progress("flow-1", "run-1");

      // Another reviewer let the run continue to its next review.
      answerRun(makeRunSummary({ status: "running", finished_at: null, revision: 4 }));
      await act(async () => {
        await queryClient.invalidateQueries({ queryKey });
      });
      await screen.findByRole("button", { name: messages.flow_runs_review_copy_draft });
      const waiting = makeRunSummary({ status: "awaiting_review", finished_at: null, revision: 5 });
      answerRun(waiting, makeRunDetail({ ...waiting, result: null }));
      state.routes[REVIEW] = () => ({ status: 503, body: { message: "Busy" } });
      await act(async () => {
        await queryClient.invalidateQueries({ queryKey });
      });

      await screen.findByText(messages.flow_runs_review_failed_to_load);
      expect(screen.queryByRole("group", { name: messages.flow_runs_review_actions })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_copy_draft }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith("Min rättning"));
    });

    it("keeps the original correction available to copy after expiry and the run moving on", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      answerReview(makeCheckpoint({ expires_at: new Date(Date.now() + 3000).toISOString() }));
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      const unsaved = "Min rättning\n  Behåll  ";
      fireEvent.change(field, { target: { value: unsaved } });
      await act(() => vi.advanceTimersByTimeAsync(3100));
      expect(screen.getByText(messages.flow_runs_review_expired_title)).toBeTruthy();
      expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();
      expect(
        screen.getByRole("button", { name: messages.flow_runs_review_copy_draft })
      ).toBeTruthy();
      answerRun(makeRunSummary({ status: "cancelled" }));
      await act(async () => {
        await queryClient.invalidateQueries({ queryKey: runKeys.run("flow-1", "run-1") });
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(screen.queryByText(messages.flow_runs_review_expired_title)).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_copy_draft }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(unsaved));
    });

    it("recognizes a saved correction after losing the save response without approving it", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Rättat svar" } });
      state.routes["PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"] =
        () => ({ status: 503, body: { message: "Lost" } });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await waitFor(() => expect(field.getAttribute("aria-invalid")).toBe("true"));
      answerReview(
        makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Rättat svar" }
        })
      );
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await screen.findByRole("button", { name: messages.flow_runs_review_approve });
      expect(screen.queryByText(messages.flow_runs_review_conflict_title)).toBeNull();
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);
    });

    it.each([403, 404])("withdraws the cached review on a %s refresh", async (status) => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Min rättning" } });
      state.routes[REVIEW] = () => ({ status, body: { message: "Denied" } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await waitFor(() => expect(field.isConnected).toBe(false));
      expect(screen.queryByText("Min rättning")).toBeNull();
      expect(screen.queryByText("Hej Anna, tack för ditt brev.")).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_approve })).toBeNull();
    });

    it("keeps a denied detail hidden across a progress change until that read succeeds", async () => {
      answerReview();
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      await screen.findByLabelText(/^Stegets text/);
      const run = runKeys.run("flow-1", "run-1");
      state.routes[DETAIL] = () => ({ status: 403, body: { message: "Denied" } });
      await act(() => queryClient.invalidateQueries({ queryKey: run }));
      await screen.findByRole("heading", { name: messages.permission_denied });

      answerRun(makeRunSummary({ status: "running", revision: 10, finished_at: null }));
      state.routes[DETAIL] = () => ({ status: 503, body: { message: "Busy" } });
      const release = holdAnswers(DETAIL);
      await act(() =>
        queryClient.invalidateQueries({ queryKey: runKeys.progress("flow-1", "run-1") })
      );
      await waitFor(() => expect(calls(DETAIL)).toHaveLength(3));
      const denied = screen.getByRole("heading", { name: messages.permission_denied });
      release();
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(denied.isConnected).toBe(true);
      expect(screen.queryByRole("heading", { name: messages.flow_runs_steps_heading })).toBeNull();

      answerRun(makeRunSummary({ status: "running", revision: 10, finished_at: null }));
      await act(() => queryClient.invalidateQueries({ queryKey: run }));
      expect(
        await screen.findByRole("heading", { name: messages.flow_runs_steps_heading })
      ).toBeTruthy();
    });

    it("checks the deadline at submit even when the background timer has not fired", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const due = Date.now() + 60_000;
      answerReview(makeCheckpoint({ expires_at: new Date(due).toISOString() }));
      renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Egen text före tidsgränsen" } });
      const approve = screen.getByRole("button", {
        name: messages.flow_runs_review_approve_changed
      });
      vi.setSystemTime(due + 1);
      fireEvent.click(approve);
      await screen.findByText(messages.flow_runs_review_expired_title);
      expect(approve.isConnected).toBe(false);
      expect(
        screen.getByDisplayValue<HTMLTextAreaElement>("Egen text före tidsgränsen").readOnly
      ).toBe(true);
      expect(
        calls("PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/")
      ).toHaveLength(0);
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);
    });

    it("keeps an edit saved at the deadline without sending a late approval", async () => {
      answerReview();
      const saved = makeCheckpoint({
        state: "edited",
        revision: 2,
        expires_at: "2020-01-01T00:00:00Z",
        current_payload_json: { text: "Rättat" }
      });
      state.routes["PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"] =
        () => {
          answerReview(saved);
          return { body: saved };
        };
      renderRun(["flows_view", "flows_manage"]);
      fireEvent.change(await screen.findByLabelText(/^Stegets text/), {
        target: { value: "Rättat" }
      });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await screen.findByText(messages.flow_runs_review_expired_title);
      expect(
        calls(
          "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
        )
      ).toHaveLength(0);
      expect(
        screen.queryByRole("button", { name: messages.flow_runs_review_copy_draft })
      ).toBeNull();
    });

    it("withholds an expired edit until the pending checkpoint read succeeds", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerReview(makeCheckpoint({ expires_at: new Date(Date.now() + 3000).toISOString() }));
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Tidsbegränsad rättning" } });
      const release = holdAnswers(REVIEW);
      const pending = queryClient.resetQueries({ queryKey: runKeys.reviews("flow-1", "run-1") });
      await waitFor(() => expect(calls(REVIEW)).toHaveLength(2));
      await act(() => vi.advanceTimersByTimeAsync(3100));
      expect(screen.queryByDisplayValue("Tidsbegränsad rättning")).toBeNull();
      release();
      await act(() => pending);
      const local = await screen.findByDisplayValue<HTMLTextAreaElement>("Tidsbegränsad rättning");
      expect(local.readOnly).toBe(true);
      expect(screen.queryByRole("group", { name: messages.flow_runs_review_actions })).toBeNull();
    });

    it("preserves a draft while a new progress key confirms the same checkpoint", async () => {
      answerReview();
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Egen rättning" } });
      const release = holdAnswers(REVIEW);
      state.routes[STATUS] = () => ({
        body: makeRunSummary({ status: "awaiting_review", finished_at: null, revision: 10 })
      });
      await act(() =>
        queryClient.invalidateQueries({ queryKey: runKeys.progress("flow-1", "run-1") })
      );
      await waitFor(() => expect(calls(REVIEW)).toHaveLength(2));
      expect(
        screen.queryByRole("button", { name: messages.flow_runs_review_approve_changed })
      ).toBeNull();
      expect(
        screen.queryByRole("button", { name: messages.flow_runs_review_copy_draft })
      ).toBeNull();
      release();
      expect(await screen.findByDisplayValue("Egen rättning")).toBeTruthy();
      expect(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      ).toBeTruthy();
    });

    it.each([403, 404])(
      "offers a local copy after write %s only once read access is confirmed",
      async (status) => {
        answerReview();
        renderRun(["flows_view", "flows_manage"]);
        const field = await screen.findByLabelText(/^Stegets text/);
        fireEvent.change(field, { target: { value: "Behåll min rättning" } });
        const patch = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
        state.routes[patch] = () => ({ status, body: { message: "Denied" } });
        const release = holdAnswers(REVIEW);
        fireEvent.click(
          screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
        );
        await waitFor(() => expect(calls(REVIEW)).toHaveLength(2));
        await waitFor(() => expect(screen.queryByDisplayValue("Behåll min rättning")).toBeNull());
        release();
        const copy = await screen.findByDisplayValue<HTMLTextAreaElement>("Behåll min rättning");
        expect(copy.readOnly).toBe(true);
        expect(
          screen.getByRole("button", { name: messages.flow_runs_review_copy_draft })
        ).toBeTruthy();
        expect(
          screen.queryByRole("button", { name: messages.flow_runs_review_approve })
        ).toBeNull();
        expect(calls(patch)).toHaveLength(1);
      }
    );

    it("withdraws only the affected copy when an earlier write is denied late", async () => {
      answerReview(makeCheckpoint({ id: "previous", step_order: 1 }));
      const { queryClient } = renderRun(["flows_view", "flows_manage"]);
      fireEvent.change(await screen.findByLabelText(/^Stegets text/), {
        target: { value: "En tidigare rättning" }
      });
      answerReview();
      await act(() =>
        queryClient.invalidateQueries({ queryKey: runKeys.reviews("flow-1", "run-1") })
      );
      await screen.findByDisplayValue("En tidigare rättning");
      const first = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(first, { target: { value: "Första ändringen" } });
      const patch = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
      state.routes[patch] = () => ({ status: 403, body: { message: "Denied" } });
      const release = holdAnswers(patch);
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_save }));
      await waitFor(() => expect(calls(patch)).toHaveLength(1));

      answerReview(
        makeCheckpoint({ id: "checkpoint-2", current_payload_json: { text: "Nästa svar" } })
      );
      await act(() =>
        queryClient.invalidateQueries({ queryKey: runKeys.reviews("flow-1", "run-1") })
      );
      const second = await screen.findByDisplayValue("Nästa svar");
      fireEvent.change(second, { target: { value: "Andra ändringen" } });
      expect(calls(REVIEW)).toHaveLength(3);
      const select = screen.getByRole("combobox", { name: messages.flow_runs_review_copy_select });
      fireEvent.click(select);
      fireEvent.click(await screen.findByRole("option", { name: "Steg 2: Skriv svar" }));
      screen.getByDisplayValue("Första ändringen").focus();
      const finish = holdAnswers(REVIEW);
      release();
      await waitFor(() => expect(calls(REVIEW)).toHaveLength(4));
      await waitFor(() => expect(screen.queryByDisplayValue("Andra ändringen")).toBeNull());
      expect(screen.queryByDisplayValue("Första ändringen")).toBeNull();
      expect(select.isConnected).toBe(false);
      expect(document.activeElement).toBe(screen.getByDisplayValue("En tidigare rättning"));
      finish();
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(await screen.findByDisplayValue("Andra ändringen")).toBeTruthy();
      expect(screen.queryByDisplayValue("Första ändringen")).toBeNull();
      expect(screen.getByRole("button", { name: messages.flow_runs_review_save })).toBeTruthy();
    });

    it("does not restore a refused correction on remount when its refresh failed", async () => {
      answerReview();
      const { queryClient, rerender } = renderRun(["flows_view", "flows_manage"]);
      const field = await screen.findByLabelText(/^Stegets text/);
      fireEvent.change(field, { target: { value: "Egen rättning" } });
      const patch = "PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/";
      state.routes[patch] = () => ({ status: 403, body: { message: "Denied" } });
      state.routes[REVIEW] = () => ({ status: 503, body: { message: "Busy" } });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await waitFor(() => expect(calls(REVIEW)).toHaveLength(2));
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(field.isConnected).toBe(false);
      rerender(<Suspense />);
      rerender(
        <Suspense>
          <FlowRunPage flowId="flow-1" runId="run-1" />
        </Suspense>
      );
      await waitFor(() => expect(calls(REVIEW)).toHaveLength(3));
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();
      expect(screen.queryByDisplayValue("Egen rättning")).toBeNull();
      expect(screen.getByText(messages.flow_runs_review_failed_to_load)).toBeTruthy();
      answerReview();
      await act(() => queryClient.invalidateQueries({ queryKey: runKeys.run("flow-1", "run-1") }));
      expect(await screen.findByLabelText(/^Stegets text/)).toBeTruthy();
      expect(screen.queryByDisplayValue("Egen rättning")).toBeNull();
    });

    it("keeps an initial detail refusal across a remount and a failed retry", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerReview();
      state.routes[DETAIL] = () => ({ status: 403, body: { message: "Denied" } });
      const { queryClient, rerender } = renderRun(["flows_view", "flows_manage"]);
      await screen.findByRole("heading", { name: messages.permission_denied });
      await waitFor(() => expect(queryClient.isFetching()).toBe(0));
      rerender(<Suspense />);

      // Only the detail has no data. Its retry must not reveal the cached review or steps.
      state.routes[DETAIL] = () => ({ status: 503, body: { message: "Busy" } });
      const release = holdAnswers(DETAIL);
      rerender(
        <Suspense>
          <FlowRunPage flowId="flow-1" runId="run-1" />
        </Suspense>
      );
      await waitFor(() => expect(calls(DETAIL)).toHaveLength(2));
      function expectDenied() {
        expect(screen.getByRole("heading", { name: messages.permission_denied })).toBeTruthy();
        expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();
        expect(
          screen.queryByRole("heading", { name: messages.flow_runs_steps_heading })
        ).toBeNull();
      }
      expectDenied();
      const back = screen.getByRole("link", { name: messages.flow_run_gone_back });
      back.focus();
      await act(async () => {
        release();
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(queryClient.isFetching()).toBe(0);
      expectDenied();
      expect(document.activeElement).toBe(back);

      answerReview();
      await act(async () => {
        await queryClient.invalidateQueries({ queryKey: runKeys.run("flow-1", "run-1") });
      });
      expect(await screen.findByLabelText(/^Stegets text/)).toBeTruthy();
      expect(calls(DETAIL)).toHaveLength(3);
    });

    it.each([
      { route: REVIEW, status: 403 },
      { route: DETAIL, status: 404 },
      { route: STEPS, status: 403 },
      { route: STATUS, status: 404 }
    ])(
      "keeps the run hidden after a $status then a 503 from $route until it answers",
      async ({ route, status }) => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        answerReview();
        const { queryClient, rerender } = renderRun(["flows_view", "flows_manage"]);
        const field = await screen.findByLabelText(/^Stegets text/);
        const heading = status === 403 ? messages.permission_denied : messages.flow_run_gone_title;
        async function refresh() {
          await act(async () => {
            await queryClient.invalidateQueries({ queryKey: runKeys.run("flow-1", "run-1") });
            await vi.advanceTimersByTimeAsync(10);
          });
        }

        state.routes[route] = () => ({ status, body: { message: "Denied" } });
        await refresh();
        expect(field.isConnected).toBe(false);
        const back = screen.getByRole("link", { name: messages.flow_run_gone_back });
        back.focus();

        state.routes[route] = () => ({ status: 503, body: { message: "Busy" } });
        await refresh();
        expect(calls(route)).toHaveLength(3);
        expect(screen.getByRole("heading", { name: heading })).toBeTruthy();
        expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();
        expect(document.activeElement).toBe(back);

        // Leaving and reopening this run shares the cache but no component state.
        rerender(<Suspense />);
        rerender(
          <Suspense>
            <FlowRunPage flowId="flow-1" runId="run-1" />
          </Suspense>
        );
        await act(() => vi.advanceTimersByTimeAsync(100));
        expect(screen.getByRole("heading", { name: heading })).toBeTruthy();
        expect(screen.queryByLabelText(/^Stegets text/)).toBeNull();

        answerReview();
        await refresh();
        expect(screen.getByLabelText(/^Stegets text/)).toBeTruthy();
        expect(screen.queryByRole("heading", { name: heading })).toBeNull();
      }
    );

    it("does not announce success when the reviewer cannot refresh the checkpoint", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      state.routes[REVIEW] = () => ({ status: 503, body: { message: "Busy" } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
      await waitFor(() =>
        expect(
          screen.getByRole<HTMLButtonElement>("button", { name: messages.flow_run_more_refresh })
            .disabled
        ).toBe(false)
      );
      expect(state.announce).not.toHaveBeenCalledWith(messages.flow_run_more_refreshed);
    });

    it("keeps the reviewer's unsaved correction when the review cannot be read again", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      fireEvent.change(within(panel).getByLabelText(/^Stegets text/), {
        target: { value: "Hej Anna, vi återkommer." }
      });

      state.routes[REVIEW] = () => ({ status: 503, body: { message: "Busy" } });
      await comeBack();

      expect(await screen.findByText(messages.query_error_refresh_title)).toBeTruthy();
      expect(screen.queryByText(messages.flow_runs_review_failed_to_load)).toBeNull();
      const kept = screen.getByRole("region", { name: "Granska steg 2: Skriv svar" });
      expect((within(kept).getByLabelText(/^Stegets text/) as HTMLTextAreaElement).value).toBe(
        "Hej Anna, vi återkommer."
      );
    });

    it("edits a structured output field by field and puts problems at the field", async () => {
      answerReview(
        makeCheckpoint({
          output_type: "json",
          current_payload_json: { structured: { mottagare: "Anna", antal: 2 } },
          original_payload_json: { structured: { mottagare: "Anna", antal: 2 } }
        })
      );
      state.routes["PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"] =
        () => ({
          status: 400,
          body: {
            message: "Review checkpoint step 2 output: 'mottagare' is too short",
            code: "typed_io_contract_violation",
            context: { payload_field: "mottagare" }
          }
        });
      const { container } = renderRun(["flows_view", "flows_manage"]);

      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      await expectNoAxeViolations(container);
      const count = within(panel).getByLabelText(/^antal/);
      fireEvent.change(count, { target: { value: "två" } });
      fireEvent.click(within(panel).getByRole("button", { name: messages.flow_runs_review_save }));
      expect(await within(panel).findByText("antal måste vara ett tal.")).toBeTruthy();
      expect(document.activeElement).toBe(count);
      expect(
        calls("PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/")
      ).toHaveLength(0);

      fireEvent.change(count, { target: { value: "3" } });
      fireEvent.change(within(panel).getByLabelText(/^mottagare/), { target: { value: "A" } });
      fireEvent.click(within(panel).getByRole("button", { name: messages.flow_runs_review_save }));
      expect(
        await within(panel).findByText(messages.flow_error_typed_io_contract_violation)
      ).toBeTruthy();
      expect(document.activeElement).toBe(within(panel).getByLabelText(/^mottagare/));
      expect(
        calls("PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/")[0]?.init
          .body
      ).toEqual({ edited_value: { mottagare: "A", antal: 3 }, expected_checkpoint_revision: 1 });
    });

    it("reviews a speaker mapping as one name per speaker", async () => {
      answerReview(
        makeCheckpoint({
          output_type: "json",
          current_payload_json: {
            structured: {
              speakers: [
                { label: "SPEAKER_00", name: "Anna", confidence: "high", evidence: "Hälsar" },
                { label: "SPEAKER_01", name: null, confidence: "low", evidence: "" }
              ]
            }
          }
        })
      );
      state.routes["PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/"] =
        () => ({
          body: makeCheckpoint({
            revision: 2,
            state: "edited",
            output_type: "json",
            current_payload_json: {
              structured: {
                speakers: [
                  { label: "SPEAKER_00", name: "Anna", confidence: "high", evidence: "Hälsar" },
                  { label: "SPEAKER_01", name: "Bo", confidence: "low", evidence: "" }
                ]
              }
            }
          })
        });
      state.routes[
        "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/approve-and-continue/"
      ] = () => ({
        body: {
          checkpoint: makeCheckpoint({ revision: 3, state: "resumed" }),
          run: makeRunSummary()
        }
      });
      const { container } = renderRun(["flows_view", "flows_manage"]);

      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      expect((within(panel).getByLabelText(/^Namn för Talare 1/) as HTMLInputElement).value).toBe(
        "Anna"
      );
      await expectNoAxeViolations(container);
      fireEvent.change(within(panel).getByLabelText(/^Namn för Talare 2/), {
        target: { value: "Bo" }
      });
      fireEvent.click(
        within(panel).getByRole("button", { name: messages.flow_runs_review_approve_changed })
      );
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_review_approved)
      );
      expect(
        calls("PATCH /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/")[0]?.init
          .body
      ).toEqual({
        edited_value: {
          speakers: [
            { label: "SPEAKER_00", name: "Anna", confidence: "high", evidence: "Hälsar" },
            { label: "SPEAKER_01", name: "Bo", confidence: "low", evidence: "" }
          ]
        },
        expected_checkpoint_revision: 1
      });
    });

    it("goes back from the reason to the decision with focus on the button that led away", async () => {
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      fireEvent.click(
        within(panel).getByRole("button", { name: messages.flow_runs_review_reject })
      );
      fireEvent.click(
        within(panel).getByRole("button", { name: messages.flow_runs_review_reject_back })
      );
      expect(document.activeElement).toBe(
        within(panel).getByRole("button", { name: messages.flow_runs_review_reject })
      );
    });

    it("retains a correction and a later change to the reason when rejecting", async () => {
      answerReview();
      const reject =
        "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/";
      const closed = makeCheckpoint({ state: "rejected", revision: 2 });
      state.routes[reject] = () => ({ body: closed });
      const release = holdAnswers(reject);
      renderRun(["flows_view", "flows_manage"]);
      const text = "  Ändrad mottagare\nBekräfta först  ";
      fireEvent.change(await screen.findByLabelText(/^Stegets text/), { target: { value: text } });
      fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_review_reject }));
      const reason = screen.getByLabelText(/^Varför avvisar du/);
      expect(screen.getByText(messages.flow_runs_review_reject_unsaved)).toBeTruthy();
      fireEvent.change(reason, { target: { value: "Fel adress" } });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_review_reject_confirm })
      );
      await waitFor(() => expect(calls(reject)).toHaveLength(1));
      expect(calls(reject)[0]?.init.body).toEqual({
        expected_checkpoint_revision: 1,
        reason: "Fel adress"
      });
      fireEvent.change(reason, { target: { value: "Kontrollera adressen" } });
      answerReview(closed);
      release();
      const local = await screen.findByLabelText<HTMLTextAreaElement>("Din ändring för steg 2");
      expect(local.value).toBe(
        text + "\n\n" + messages.flow_runs_review_reject_reason + "\nKontrollera adressen"
      );
      expect(local.readOnly).toBe(true);
    });

    it("asks for a reason before rejecting", async () => {
      answerReview();
      state.routes[
        "POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/"
      ] = () => ({ body: makeCheckpoint({ state: "rejected" }) });
      renderRun(["flows_view", "flows_manage"]);

      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      fireEvent.click(
        within(panel).getByRole("button", { name: messages.flow_runs_review_reject })
      );
      const confirm = within(panel).getByRole("button", {
        name: messages.flow_runs_review_reject_confirm
      });
      fireEvent.click(confirm);
      expect(
        await within(panel).findByText(messages.flow_runs_review_reject_reason_required)
      ).toBeTruthy();
      expect(document.activeElement).toBe(within(panel).getByLabelText(/^Varför avvisar du/));

      // Over the limit is said at the field, without asking the core.
      fireEvent.change(within(panel).getByLabelText(/^Varför avvisar du/), {
        target: { value: "x".repeat(1025) }
      });
      fireEvent.click(confirm);
      expect(
        await within(panel).findByText(
          messages.flow_runs_review_reject_reason_too_long.replace("{max}", "1024")
        )
      ).toBeTruthy();
      expect(
        calls("POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/")
      ).toHaveLength(0);
      await expectNoAxeViolations(panel);

      fireEvent.change(within(panel).getByLabelText(/^Varför avvisar du/), {
        target: { value: "Fel mottagare" }
      });
      fireEvent.click(confirm);
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_review_rejected)
      );
      expect(
        calls("POST /api/v1/flows/{id}/runs/{run_id}/review-checkpoints/{checkpoint_id}/reject/")[0]
          ?.init.body
      ).toEqual({ expected_checkpoint_revision: 1, reason: "Fel mottagare" });
    });

    it("shows another reviewer's edit and approval on coming back, though the run did not move", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const region = { name: "Granska steg 2: Skriv svar" };
      const text = () =>
        within(screen.getByRole("region", region)).getByLabelText<HTMLTextAreaElement>(
          /^Stegets text/
        ).value;
      await screen.findByRole("region", region);
      expect(text()).toBe("Hej Anna, tack för ditt brev.");

      // An edit moves the checkpoint and the step's output, not the run.
      state.routes[REVIEW] = () => ({
        body: makeCheckpoint({
          revision: 2,
          state: "edited",
          current_payload_json: { text: "Hej Anna, vi återkommer." }
        })
      });
      await comeBack();
      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_runs_review_load_saved })
      );
      expect(text()).toBe("Hej Anna, vi återkommer.");
      expect(calls(STEPS)).toHaveLength(2);

      // So does approving it without letting the run go on.
      state.routes[REVIEW] = () => ({
        body: makeCheckpoint({
          revision: 3,
          state: "approved",
          current_payload_json: { text: "Hej Anna, vi återkommer." }
        })
      });
      await comeBack();
      expect(
        await screen.findByRole("button", { name: messages.flow_runs_review_resume })
      ).toBeTruthy();
      // The run's detail, read once for its version, is not read again.
      expect(calls(DETAIL)).toHaveLength(1);
    });

    it("docks the decision under the thumb on a phone, and keeps it in reach elsewhere", async () => {
      setViewport("phone");
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const panel = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      const docked = within(panel).getByRole("group", { name: messages.flow_runs_review_actions });
      expect(
        within(docked).getByRole("button", { name: messages.flow_runs_review_approve })
      ).toBeTruthy();
      expect(
        within(docked).getByRole("button", { name: messages.flow_runs_review_reject })
      ).toBeTruthy();
      // The decision comes first: the run's own buttons follow the panel, not the title.
      const refresh = screen.getByRole("button", { name: messages.flow_run_more_refresh });
      expect(
        panel.compareDocumentPosition(refresh) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
      cleanup();

      setViewport("tablet-portrait");
      answerReview();
      renderRun(["flows_view", "flows_manage"]);
      const wide = await screen.findByRole("region", { name: "Granska steg 2: Skriv svar" });
      // Wider, the bar sticks to the bottom of the view while a long transcript scrolls.
      const sticky = within(wide).getByRole("group", { name: messages.flow_runs_review_actions });
      expect(sticky.hasAttribute("data-docked-actions")).toBe(false);
      expect(sticky.className).toContain("sticky");
      expect(
        within(sticky).getByRole("button", { name: messages.flow_runs_review_approve })
      ).toBeTruthy();
      // From a tablet up they stay in the header, beside the title.
      const header = screen.getByRole("button", { name: messages.flow_run_more_refresh });
      expect(wide.compareDocumentPosition(header) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    });

    it("offers no decision once the review time has run out", async () => {
      answerReview(makeCheckpoint({ expires_at: "2026-10-01T00:00:00Z" }));
      renderRun(["flows_view", "flows_manage"]);
      expect(await screen.findByText(messages.flow_runs_review_expired_title)).toBeTruthy();
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_approve })).toBeNull();
    });

    it("takes the decision away the moment the review time runs out, without reading it again", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerReview(makeCheckpoint({ expires_at: new Date(Date.now() + 1_000).toISOString() }));
      renderRun(["flows_view", "flows_manage"]);
      expect(
        await screen.findByRole("button", { name: messages.flow_runs_review_approve })
      ).toBeTruthy();
      const reads = calls(REVIEW).length + calls(STATUS).length;

      await act(() => vi.advanceTimersByTimeAsync(1_000));
      expect(screen.getByText(messages.flow_runs_review_expired_title)).toBeTruthy();
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_approve })).toBeNull();
      expect(calls(REVIEW).length + calls(STATUS).length).toBe(reads);
    });

    it("closes an open rejection when the deadline passes", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerReview(makeCheckpoint({ expires_at: new Date(Date.now() + 1_000).toISOString() }));
      renderRun(["flows_view", "flows_manage"]);
      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_runs_review_reject })
      );
      const confirm = { name: messages.flow_runs_review_reject_confirm };
      fireEvent.change(screen.getByLabelText(/^Varför avvisar du/), {
        target: { value: "Fel adressat" }
      });
      expect(screen.getByRole("button", confirm)).toBeTruthy();

      await act(() => vi.advanceTimersByTimeAsync(1_100));
      expect(screen.getByText(messages.flow_runs_review_expired_title)).toBeTruthy();
      expect(screen.queryByRole("button", confirm)).toBeNull();
      expect(screen.queryByLabelText(/^Varför avvisar du/)).toBeNull();
      expect(screen.getByDisplayValue<HTMLTextAreaElement>("Fel adressat").readOnly).toBe(true);
      expect(document.activeElement).not.toBe(document.body);
      expect(document.activeElement?.textContent).toContain(
        messages.flow_runs_review_expired_title
      );
    });

    it("shows the output to someone who may not review, and says who can", async () => {
      answerReview();
      renderRun(["flows_view", "flows_run"]);
      expect(await screen.findByText(messages.flow_runs_review_not_allowed)).toBeTruthy();
      expect(screen.getByText("Hej Anna, tack för ditt brev.")).toBeTruthy();
      expect(screen.queryByRole("button", { name: messages.flow_runs_review_approve })).toBeNull();
    });
  });

  describe("transcript", () => {
    const SOURCE =
      "GET /api/v1/flows/{flow_id}/runs/{run_id}/steps/{step_id}/attempts/{attempt_no}/transcript-source/";
    const CORRECTIONS = "GET /api/v1/flows/{id}/runs/{run_id}/transcript-corrections/";
    const EDIT = "PATCH /api/v1/flows/{id}/runs/{run_id}/steps/{step_id}/transcript-corrections/";

    function answerAudioRun() {
      answerRun(makeRunSummary());
      state.routes[STEPS] = () => ({
        body: [
          makeRunStep(1, {
            input_payload_json: {
              transcription: { file_ids: ["audio-1"], source: { attempt_no: 1 } }
            }
          }),
          makeRunStep(2)
        ]
      });
      state.routes[SOURCE] = () => ({
        body: {
          status: "present",
          run_id: "run-1",
          step_id: "step-1",
          attempt_no: 1,
          source_hash: "hash-1",
          bounds: { segments_bytes: 1, detail_bytes: 0, words_bytes: 0, segments_count: 2 },
          component_omissions: {},
          start_segment_index: 0,
          page_size: 200,
          max_response_bytes: 1000000,
          next_segment_index: null,
          segments: [
            {
              segment_index: 0,
              file_index: 0,
              start: 0,
              end: 3,
              speaker: "SPEAKER_00",
              text: "Välkomna."
            },
            {
              segment_index: 1,
              file_index: 0,
              start: 65,
              end: 70,
              speaker: "SPEAKER_01",
              text: "Tack."
            }
          ]
        }
      });
      state.routes[CORRECTIONS] = () => ({ body: [] });
    }

    /** Opens the step's transcript, which a run that had ended shows closed. */
    async function openTranscript() {
      const trigger = await screen.findByRole("button", {
        name: new RegExp(
          `^(${messages.flow_runs_transcript_heading}|${messages.flow_runs_transcript_and_speakers})$`
        )
      });
      if (trigger.getAttribute("aria-expanded") === "false") fireEvent.click(trigger);
    }

    /** The lines of the step's transcript, opened. */
    async function transcriptLines() {
      await openTranscript();
      return screen.findByRole("list", { name: messages.flow_runs_transcript_lines });
    }

    it("shows the transcript once, in its step, and opens the steps for it on a phone", async () => {
      for (const viewport of ["phone", "tablet-portrait"] as const) {
        setViewport(viewport);
        answerAudioRun();
        renderRun(["flows_view", "flows_manage"]);
        const lines = await transcriptLines();
        expect(
          screen.getAllByRole("list", { name: messages.flow_runs_transcript_lines })
        ).toHaveLength(1);
        expect(lines.closest("article")).toBe(
          screen.getByRole("article", { name: "Steg 1: Sammanfatta" })
        );
        // No section of its own beside the steps.
        expect(
          screen.queryByRole("heading", { level: 2, name: messages.flow_runs_transcript_heading })
        ).toBeNull();
        if (viewport === "phone") {
          const steps = screen.getByRole("button", { name: messages.flow_runs_steps_heading });
          expect(steps.getAttribute("aria-expanded")).toBe("true");
        }
        cleanup();
      }
    });

    describe("while a finished run's result is on its way", () => {
      const REVISIONS =
        "GET /api/v1/flows/{id}/runs/{run_id}/transcript-corrections/{step_id}/revisions";
      const FLOW = "GET /api/v1/flows/{id}/";
      const asked = () => state.stub.calls.map((call) => `${call.method} ${call.path}`);

      function version(revision: number) {
        return {
          id: `rev-${revision}`,
          correction_set_id: "set-1",
          created_at: "2026-10-21T09:00:00Z",
          edited_by_principal_type: "user",
          edited_by_user_id: "user-1",
          edited_by_service_id: null,
          flow_id: "flow-1",
          flow_run_id: "run-1",
          step_id: "step-1",
          tenant_id: "tenant-1",
          revision,
          segments_hash: "hash-1",
          occurrences_json: [],
          speaker_edits_json: [],
          speaker_names: {}
        };
      }

      /**
       * A finished audio run whose result is on its way: its first step searched knowledge, its
       * transcript has a history of two pages, and its trace can be read.
       */
      function answerSendingAudioRun() {
        answerAudioRun();
        answerSentAfterRun(resultDelivery());
        answerEvidence();
        state.routes[STEPS] = () => ({
          body: [
            makeRunStep(1, {
              input_payload_json: {
                transcription: { file_ids: ["audio-1"], source: { attempt_no: 1 } },
                rag: { status: "no_chunks" }
              }
            }),
            makeRunStep(2, {
              output_payload_json: { text: "" },
              diagnostics: [
                {
                  code: "run_result_sent_after_run",
                  message: "Sent after the run.",
                  severity: "info"
                }
              ]
            })
          ]
        });
        // A saved correction: the transcript offers its history.
        state.routes[CORRECTIONS] = () => ({
          body: [
            {
              flow_run_id: "run-1",
              step_id: "step-1",
              created_at: "2026-10-21T09:00:00Z",
              updated_at: "2026-10-21T09:00:00Z",
              edited_by_principal_type: "user",
              schema_version: 3,
              segments_hash: "hash-1",
              stale: false,
              revision: 2,
              occurrences: [],
              speaker_edits: [],
              speaker_names: {}
            }
          ]
        });
        state.routes[REVISIONS] = (init: { params: { query?: { after_revision?: number } } }) => {
          const second = init.params.query?.after_revision !== undefined;
          return {
            body: {
              baseline: {
                revision: 0,
                occurrences_json: [],
                speaker_edits_json: [],
                speaker_names: {}
              },
              truncated: false,
              next_after_revision: second ? null : 1,
              items: [version(second ? 2 : 1)]
            }
          };
        };
      }

      /**
       * Away past the app's 30 s and back, by the tab or the network: the requests the return
       * made. Focus and the network are given back even when an assertion fails.
       */
      async function away(how: "focus" | "network") {
        const set = (on: boolean) =>
          how === "focus" ? focusManager.setFocused(on) : onlineManager.setOnline(on);
        await act(() => vi.advanceTimersByTimeAsync(100));
        const before = asked().length;
        try {
          act(() => set(false));
          await act(() => vi.advanceTimersByTimeAsync(31_000));
          expect(asked().slice(before)).toEqual([]);
          act(() => set(true));
          await act(() => vi.advanceTimersByTimeAsync(100));
          return asked().slice(before);
        } finally {
          focusManager.setFocused(undefined);
          onlineManager.setOnline(true);
        }
      }

      /** Only the result's status, once, besides the flow the page frame reads. */
      function onlyTheStatus(reads: string[]) {
        expect(reads.filter((read) => read !== FLOW)).toEqual([STATUS]);
      }

      const delivered = () =>
        makeRunSummary({
          result_delivery: resultDelivery({
            delivery_status: "delivered",
            delivery_attempts: 1,
            delivered_at: "2026-10-21T08:01:09Z",
            state: "delivered"
          })
        });

      it("reads only the result's status on return, with the transcript, its history, the trace and the knowledge open, and reads the run again once the result is delivered", async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        answerSendingAudioRun();
        renderRun(["flows_view", "flows_manage"]);
        await transcriptLines();
        expect(
          screen.getByRole("region", { name: messages.flow_run_extras_send_heading })
        ).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: messages.flow_run_extras_trace_show }));
        await screen.findByRole("button", { name: messages.flow_run_extras_debug_copy });
        fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_knowledge_heading }));
        fireEvent.click(
          await screen.findByRole("button", { name: messages.flow_runs_knowledge_show })
        );

        // The history opens and shows its second page while the result is on its way.
        fireEvent.click(
          await screen.findByRole("button", { name: messages.flow_transcript_history_heading })
        );
        const history = await screen.findByRole("list", {
          name: messages.flow_transcript_history_heading
        });
        expect(within(history).getByText(/Version 1/)).toBeTruthy();
        fireEvent.click(
          screen.getByRole("button", { name: messages.flow_transcript_history_more })
        );
        expect(await within(history).findByText(/Version 2/)).toBeTruthy();
        expect(calls(REVISIONS)).toHaveLength(2);

        // Each return reads the result's status once, and nothing of the finished run itself.
        const reads = { focus: await away("focus"), network: await away("network") };
        onlyTheStatus(reads.focus);
        onlyTheStatus(reads.network);

        // Delivered, as the next poll sees: a return reads the finished run again.
        state.routes[STATUS] = () => ({ body: delivered() });
        // A minute in, the result's status is read every 5 s.
        await act(() => vi.advanceTimersByTimeAsync(5_100));
        expect(await screen.findByText(messages.flow_runs_result_delivered)).toBeTruthy();
        const afterDelivery = await away("focus");
        expect(afterDelivery).toContain(GRAPH);
        expect(afterDelivery).toContain(CORRECTIONS);
        expect(afterDelivery).toContain(REVISIONS);
      });

      it("reads the finished run again on the next stale return once the page has shown its result delivered", async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        answerSendingAudioRun();
        const { rerender } = renderRun(["flows_view", "flows_manage"]);
        await transcriptLines();

        // Half a minute in, the result's status is read every 5 s: one window holds a poll.
        await act(() => vi.advanceTimersByTimeAsync(31_000));
        const polled = calls(STATUS).length;
        await act(() => vi.advanceTimersByTimeAsync(5_100));
        expect(calls(STATUS).length).toBeGreaterThan(polled);

        // The page opens again and its status read finds the result delivered: shown, once read.
        state.routes[STATUS] = () => ({ body: delivered() });
        const statuses = calls(STATUS).length;
        rerender(<div />);
        rerender(
          <Suspense>
            <FlowRunPage flowId="flow-1" runId="run-1" />
          </Suspense>
        );
        await transcriptLines();
        expect(await screen.findByText(messages.flow_runs_result_delivered)).toBeTruthy();
        await act(() => vi.advanceTimersByTimeAsync(100));
        expect(calls(STATUS)).toHaveLength(statuses + 1);

        // Settled: the next stale return reads the finished run again, its graph and corrections.
        const reads = await away("focus");
        expect(reads).toContain(GRAPH);
        expect(reads).toContain(CORRECTIONS);
      });

      it("follows the result sent again after it was given up when the page opens again, through returns to its acknowledgement", async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        answerSendingAudioRun();
        const { rerender } = renderRun(["flows_view", "flows_manage"]);
        await transcriptLines();
        const region = () =>
          screen.getByRole("region", { name: messages.flow_run_extras_send_heading });

        // Half a minute in, a poll finds it given up.
        await act(() => vi.advanceTimersByTimeAsync(31_000));
        state.routes[STATUS] = () => ({
          body: makeRunSummary({
            result_delivery: resultDelivery({
              delivery_status: "dead_lettered",
              delivery_attempts: 5,
              dead_lettered_at: "2026-10-21T08:02:00Z",
              updated_at: "2026-10-21T08:02:00Z",
              state: "dead_lettered"
            })
          })
        });
        await act(() => vi.advanceTimersByTimeAsync(5_100));
        expect(
          await within(region()).findByText(messages.flow_run_extras_send_dead_lettered)
        ).toBeTruthy();

        // Sent again: the same row is pending once more, and its time moves on.
        state.routes[STATUS] = () => ({
          body: makeRunSummary({
            result_delivery: resultDelivery({ updated_at: "2026-10-21T08:03:00Z" })
          })
        });
        // The page opens again, and its status read finds the result sent again.
        rerender(<div />);
        rerender(
          <Suspense>
            <FlowRunPage flowId="flow-1" runId="run-1" />
          </Suspense>
        );
        await transcriptLines();
        await act(() => vi.advanceTimersByTimeAsync(100));
        expect(within(region()).getByText(messages.flow_run_extras_send_sending)).toBeTruthy();
        expect(screen.queryByText(messages.flow_run_extras_send_dead_lettered)).toBeNull();

        // The result's status is followed again: one window holds a poll.
        const statuses = calls(STATUS).length;
        await act(() => vi.advanceTimersByTimeAsync(2_100));
        expect(calls(STATUS).length).toBeGreaterThan(statuses);

        // The history, open at its second page while the result is on its way.
        fireEvent.click(
          await screen.findByRole("button", { name: messages.flow_transcript_history_heading })
        );
        const history = await screen.findByRole("list", {
          name: messages.flow_transcript_history_heading
        });
        expect(await within(history).findByText(/Version 1/)).toBeTruthy();
        fireEvent.click(
          screen.getByRole("button", { name: messages.flow_transcript_history_more })
        );
        expect(await within(history).findByText(/Version 2/)).toBeTruthy();

        // Each return reads the result's status once, and nothing of the finished run itself.
        const reads = { focus: await away("focus"), network: await away("network") };
        onlyTheStatus(reads.focus);
        onlyTheStatus(reads.network);
        expect(
          screen.getByRole("list", { name: messages.flow_runs_transcript_lines })
        ).toBeTruthy();
        expect(
          within(
            screen.getByRole("list", { name: messages.flow_transcript_history_heading })
          ).getByText(/Version 2/)
        ).toBeTruthy();

        // The receiver has it.
        state.routes[STATUS] = () => ({
          body: makeRunSummary({
            result_delivery: resultDelivery({
              delivery_status: "delivered",
              delivery_attempts: 1,
              delivered_at: "2026-10-21T08:04:00Z",
              updated_at: "2026-10-21T08:04:00Z",
              state: "delivered"
            })
          })
        });
        await act(() => vi.advanceTimersByTimeAsync(5_100));
        expect(
          await within(region()).findByText(messages.flow_run_extras_send_delivered)
        ).toBeTruthy();
      });
    });

    it("shows a transcribing step's transcript as the step's result, and its text when it has no lines", async () => {
      answerAudioRun();
      state.routes[GRAPH] = () => ({
        body: {
          ...graph,
          nodes: graph.nodes.map((node) =>
            node.step_order === 1 ? { ...node, output_mode: "transcribe_only" } : node
          )
        }
      });
      renderRun(["flows_view", "flows_manage"]);
      const lines = await transcriptLines();
      const card = screen.getByRole("article", { name: "Steg 1: Sammanfatta" });
      // The transcript is the step's result, not a section beside it.
      const results = within(card).getAllByRole("button", {
        name: messages.flow_runs_transcript_heading
      });
      expect(results).toHaveLength(1);
      expect(results[0]!.getAttribute("aria-expanded")).toBe("true");
      expect(card.contains(lines)).toBe(true);
      expect(within(card).queryByText("Resultat från steg 1")).toBeNull();
      expect(
        within(card).queryByRole("button", { name: messages.flow_runs_step_output })
      ).toBeNull();
      cleanup();

      answerAudioRun();
      state.routes[GRAPH] = () => ({
        body: {
          ...graph,
          nodes: graph.nodes.map((node) =>
            node.step_order === 1 ? { ...node, output_mode: "transcribe_only" } : node
          )
        }
      });
      state.routes[SOURCE] = () => ({
        body: {
          status: "omitted",
          run_id: "run-1",
          step_id: "step-1",
          attempt_no: 1,
          reason: 1,
          bounds: { segments_bytes: 0, detail_bytes: 0, words_bytes: 0, segments_count: 0 }
        }
      });
      renderRun(["flows_view", "flows_manage"]);
      await openTranscript();
      expect(await screen.findByText(messages.flow_runs_transcript_omitted)).toBeTruthy();
      expect(
        within(screen.getByRole("article", { name: "Steg 1: Sammanfatta" })).getByText(
          "Resultat från steg 1"
        )
      ).toBeTruthy();
    });

    it("keeps a transcribing step's text, and says it is shortened, when its transcript cannot be read", async () => {
      answerAudioRun();
      state.routes[GRAPH] = () => ({
        body: {
          ...graph,
          nodes: graph.nodes.map((node) =>
            node.step_order === 1 ? { ...node, output_mode: "transcribe_only" } : node
          )
        }
      });
      state.routes[STEPS] = () => ({
        body: [
          makeRunStep(1, {
            input_payload_json: {
              transcription: { file_ids: ["audio-1"], source: { attempt_no: 1 } }
            },
            output_payload_json: { text: "Resultat från steg 1", text_overflow: true }
          }),
          makeRunStep(2)
        ]
      });
      state.routes[SOURCE] = () => ({
        status: 503,
        body: { message: "Unavailable", code: "unavailable" }
      });
      renderRun(["flows_view", "flows_manage"]);
      await openTranscript();

      expect(await screen.findByText(messages.flow_runs_transcript_failed)).toBeTruthy();
      const card = screen.getByRole("article", { name: "Steg 1: Sammanfatta" });
      expect(within(card).getByText("Resultat från steg 1")).toBeTruthy();
      expect(within(card).getByText(messages.flow_runs_output_overflow)).toBeTruthy();
      // What shows is the step's own text, so a copy of it is honest here.
      expect(
        within(card).getByRole("button", { name: messages.flow_run_more_copy_output })
      ).toBeTruthy();
    });

    it("keeps unsaved transcript text and speaker names when the layout changes", async () => {
      setViewport("tablet-portrait");
      answerAudioRun();
      renderRun(["flows_view", "flows_manage"]);
      const lines = await transcriptLines();
      fireEvent.change(screen.getByLabelText("Namn för Talare 1"), { target: { value: "Anna" } });
      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      fireEvent.change(screen.getByLabelText("Texten på raden 1:05"), {
        target: { value: "Tack så mycket." }
      });

      for (const viewport of ["phone", "tablet-portrait"] as const) {
        act(() => setViewport(viewport));
        // The steps render anew in the other layout, with the ended run's transcript closed.
        await openTranscript();
        expect([
          screen.queryByLabelText<HTMLInputElement>("Namn för Talare 1")?.value,
          screen.queryByLabelText<HTMLTextAreaElement>("Texten på raden 1:05")?.value
        ]).toEqual(["Anna", "Tack så mycket."]);
      }
      expect(calls(EDIT)).toHaveLength(0);
    });

    it("shows each line with its time and speaker, and saves the speakers' names", async () => {
      answerAudioRun();
      state.routes[EDIT] = () => ({ body: {} });
      const { container } = renderRun(["flows_view", "flows_manage"]);

      const lines = await transcriptLines();
      expect(within(lines).getByText("1:05")).toBeTruthy();
      expect(within(lines).getByText("Talare 2")).toBeTruthy();
      await expectNoAxeViolations(container);

      fireEvent.change(screen.getByLabelText("Namn för Talare 1"), { target: { value: "Anna" } });
      fireEvent.click(
        screen.getByRole("button", { name: messages.flow_runs_transcript_names_save })
      );
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_runs_transcript_names_saved)
      );
      expect(calls(EDIT)[0]?.init.body).toEqual({
        expected_revision: null,
        segments_hash: "hash-1",
        occurrences: [],
        speaker_edits: [],
        speaker_names: { SPEAKER_00: "Anna", SPEAKER_01: null }
      });
      // The run's reads are read again, the attempt's transcript source is not:
      // naming the speakers changes the corrections, never the source.
      await waitFor(() => expect(calls(CORRECTIONS)).toHaveLength(2));
      await waitFor(() => expect(calls(STEPS)).toHaveLength(2));
      expect(calls(SOURCE)).toHaveLength(1);
    });

    it("reads the transcript source and the word timings again on Refresh", async () => {
      const WORDS = "GET /api/v1/flows/{id}/runs/{run_id}/steps/{step_id}/transcript-words/";
      answerAudioRun();
      state.routes["POST /api/v1/flows/{id}/runs/{run_id}/input-files/{file_id}/signed-url/"] =
        () => ({
          body: {
            url: "http://backend:8000/api/v1/files/audio-1/download/?token=t0k3n",
            expires_at: "2026-10-21T10:00:00Z"
          }
        });
      state.routes[WORDS] = () => ({ status: 404, body: { detail: "No word timings" } });
      // Refresh is offered while the run moves.
      state.routes[STATUS] = () => ({
        body: makeRunSummary({ status: "running", finished_at: null })
      });
      const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      renderRun(["flows_view"]);

      const lines = await transcriptLines();
      fireEvent.click(within(lines).getByRole("button", { name: /^Spela från 1:05/ }));
      await screen.findByLabelText(messages.flow_transcript_audio_label);
      await waitFor(() => expect(calls(WORDS)).toHaveLength(1));
      expect(calls(SOURCE)).toHaveLength(1);

      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_run_more_refreshed)
      );
      expect(calls(SOURCE)).toHaveLength(2);
      expect(calls(WORDS)).toHaveLength(2);
      play.mockRestore();
    });

    it("reads the run's detail, steps and evidence again when the run moved, never on a refocus", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerAudioRun();
      answerEvidence();
      renderRun(["flows_view"]);
      await transcriptLines();
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_extras_trace_show }));
      await screen.findByRole("button", { name: messages.flow_run_extras_debug_copy });
      const audited = () => [DETAIL, STEPS, CORRECTIONS, EVIDENCE].map((r) => calls(r).length);
      expect(audited()).toEqual([1, 1, 1, 1]);

      // Back to the tab twice, after the app's 30 s: the content-free status is
      // read again, the run's detail, steps and evidence are not. Corrections,
      // which change on a finished run too, are read once more.
      await act(() => vi.advanceTimersByTimeAsync(31_000));
      for (let i = 0; i < 2; i++) {
        act(() => {
          focusManager.setFocused(false);
          focusManager.setFocused(true);
        });
        await act(() => vi.advanceTimersByTimeAsync(100));
      }
      focusManager.setFocused(undefined);
      await waitFor(() => expect(calls(STATUS)).toHaveLength(2));
      expect(audited()).toEqual([1, 1, 2, 1]);

      // The run moved on (a new revision): its detail and steps are read once more.
      state.routes[STATUS] = () => ({ body: makeRunSummary({ revision: 9 }) });
      await act(() => vi.advanceTimersByTimeAsync(31_000));
      act(() => {
        focusManager.setFocused(false);
        focusManager.setFocused(true);
      });
      focusManager.setFocused(undefined);
      await waitFor(() => expect(calls(DETAIL)).toHaveLength(2));
      await waitFor(() => expect(calls(STEPS)).toHaveLength(2));
      await act(() => vi.advanceTimersByTimeAsync(100));
      expect(audited()).toEqual([2, 2, 3, 1]);
    });

    it("shows a correction saved elsewhere on a finished run on coming back", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerAudioRun();
      renderRun(["flows_view"]);
      const lines = await transcriptLines();
      expect(within(lines).getByText("Tack.")).toBeTruthy();

      // Another reviewer corrects a line; the run itself does not move.
      state.routes[CORRECTIONS] = () => ({
        body: [
          {
            flow_run_id: "run-1",
            step_id: "step-1",
            created_at: "2026-10-21T09:00:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            edited_by_principal_type: "user",
            schema_version: 3,
            segments_hash: "hash-1",
            stale: false,
            revision: 1,
            occurrences: [
              {
                segment_index: 1,
                char_start: 0,
                char_end: 4,
                original: "Tack",
                corrected: "Tackar"
              }
            ],
            speaker_edits: [],
            speaker_names: {}
          }
        ]
      });
      await comeBack();
      expect(await within(lines).findByText(/Tackar/)).toBeTruthy();
      expect(calls(STEPS)).toHaveLength(1);
    });

    it("plays the audio from a line or a word and marks the line playing", async () => {
      answerAudioRun();
      state.routes["POST /api/v1/flows/{id}/runs/{run_id}/input-files/{file_id}/signed-url/"] =
        () => ({
          body: {
            url: "http://backend:8000/api/v1/files/audio-1/download/?token=t0k3n",
            expires_at: "2026-10-21T10:00:00Z"
          }
        });
      state.routes["GET /api/v1/flows/{id}/runs/{run_id}/steps/{step_id}/transcript-words/"] =
        () => ({
          body: {
            alignment: "provider_words",
            created_at: "2026-10-21T09:00:00Z",
            flow_run_id: "run-1",
            step_id: "step-1",
            segments_hash: "hash-1",
            stale: false,
            segments: [
              {
                segment_index: 1,
                words: [{ word: "Tack.", start: 65.5, end: 66, probability: 0.9 }]
              }
            ]
          }
        });
      const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      const { container } = renderRun(["flows_view"]);

      const lines = await transcriptLines();
      fireEvent.click(within(lines).getByRole("button", { name: /^Spela från 1:05/ }));
      const audio = await screen.findByLabelText<HTMLAudioElement>(
        messages.flow_transcript_audio_label
      );
      expect(audio.getAttribute("src")).toBe("/api/v1/files/audio-1/download/?token=t0k3n");
      fireEvent.loadedMetadata(audio);
      expect(audio.currentTime).toBe(65);
      expect(play).toHaveBeenCalled();

      Object.defineProperty(audio, "currentTime", {
        configurable: true,
        writable: true,
        value: 65.7
      });
      fireEvent.timeUpdate(audio);
      const playing = within(lines).getByRole("button", { name: /^Spela från 1:05/ });
      await waitFor(() => expect(playing.getAttribute("aria-current")).toBe("time"));
      expect(
        within(lines)
          .getByRole("button", { name: /^Spela från 0:00/ })
          .getAttribute("aria-current")
      ).toBeNull();
      // The word playing is marked for the eye only, once the word timings came.
      await waitFor(() => {
        fireEvent.timeUpdate(audio);
        expect(within(playing.closest("li")!).getByText("Tack.").className).toContain(
          "bg-ax-accent-muted"
        );
      });
      expect(container.querySelector("[aria-live] [data-word]")).toBeNull();
      await expectNoAxeViolations(container);
      play.mockRestore();
    });

    it("corrects a line's text, shows it corrected and reverts the correction", async () => {
      answerAudioRun();
      let revision = 0;
      state.routes[EDIT] = (init: { body: Record<string, unknown> }) => {
        revision += 1;
        return {
          body: {
            flow_run_id: "run-1",
            step_id: "step-1",
            created_at: "2026-10-21T09:00:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            edited_by_principal_type: "user",
            schema_version: 3,
            segments_hash: "hash-1",
            stale: false,
            revision,
            occurrences: init.body.occurrences,
            speaker_edits: init.body.speaker_edits,
            speaker_names: init.body.speaker_names ?? {}
          }
        };
      };
      const { container } = renderRun(["flows_view", "flows_manage"]);
      const lines = await transcriptLines();

      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      const field = within(lines).getByLabelText("Texten på raden 1:05");
      expect(document.activeElement).toBe(field);
      await expectNoAxeViolations(container);
      fireEvent.change(field, { target: { value: "Tack så mycket." } });
      fireEvent.click(
        within(lines).getByRole("button", { name: messages.flow_transcript_line_save })
      );

      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_line_saved)
      );
      expect(calls(EDIT)[0]?.init.body).toEqual({
        expected_revision: null,
        segments_hash: "hash-1",
        schema_version: 3,
        occurrences: [
          { segment_index: 1, char_start: 4, char_end: 5, original: ".", corrected: " så mycket." }
        ],
        speaker_edits: [],
        speaker_names: {}
      });
      expect(await within(lines).findByText(/Tack så mycket\./)).toBeTruthy();
      expect(within(lines).getByText(messages.flow_transcript_line_corrected)).toBeTruthy();
      // Focus goes back to the line's edit button.
      expect(document.activeElement).toBe(
        within(lines).getByRole("button", { name: "Rätta raden 1:05" })
      );

      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      expect(within(lines).getByText("Ursprunglig text: Tack.")).toBeTruthy();
      fireEvent.click(
        within(lines).getByRole("button", { name: messages.flow_transcript_line_revert })
      );
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_line_reverted)
      );
      expect(calls(EDIT)[1]?.init.body).toMatchObject({ expected_revision: 1, occurrences: [] });
      await waitFor(() =>
        expect(within(lines).queryByText(messages.flow_transcript_line_corrected)).toBeNull()
      );
    });

    it("gives a line, or a marked part of it, to another speaker", async () => {
      answerAudioRun();
      let revision = 0;
      state.routes[EDIT] = (init: { body: Record<string, unknown> }) => {
        revision += 1;
        return {
          body: {
            flow_run_id: "run-1",
            step_id: "step-1",
            created_at: "2026-10-21T09:00:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            edited_by_principal_type: "user",
            schema_version: 3,
            segments_hash: "hash-1",
            stale: false,
            revision,
            occurrences: init.body.occurrences,
            speaker_edits: init.body.speaker_edits,
            speaker_names: init.body.speaker_names ?? {}
          }
        };
      };
      const { container } = renderRun(["flows_view", "flows_manage"]);
      const lines = await transcriptLines();

      // The whole line, unsure.
      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      await expectNoAxeViolations(container);
      fireEvent.click(within(lines).getByLabelText(messages.flow_transcript_speaker_unsure));
      fireEvent.click(
        within(lines).getByRole("button", { name: messages.flow_transcript_speaker_apply })
      );
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_speaker_saved)
      );
      expect(calls(EDIT)[0]?.init.body).toMatchObject({
        speaker_edits: [
          {
            segment_index: 1,
            char_start: null,
            char_end: null,
            original: null,
            original_speaker: "SPEAKER_01",
            speaker: "SPEAKER_00",
            decision: "unresolved"
          }
        ]
      });
      expect(
        await within(lines).findByText(messages.flow_transcript_speaker_unresolved)
      ).toBeTruthy();

      // The marked part of a line.
      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 0:00" }));
      const field = within(lines).getByLabelText<HTMLTextAreaElement>("Texten på raden 0:00");
      field.setSelectionRange(0, 4);
      fireEvent.click(
        within(lines).getByRole("radio", { name: messages.flow_transcript_speaker_scope_selection })
      );
      fireEvent.click(
        within(lines).getByRole("button", { name: messages.flow_transcript_speaker_apply })
      );
      await waitFor(() => expect(calls(EDIT)).toHaveLength(2));
      expect(calls(EDIT)[1]?.init.body).toMatchObject({
        expected_revision: 1,
        speaker_edits: [
          {
            segment_index: 0,
            char_start: 0,
            char_end: 4,
            original: "Välk",
            original_speaker: "SPEAKER_00",
            speaker: "SPEAKER_01",
            decision: "confirmed"
          },
          { segment_index: 1, speaker: "SPEAKER_00", decision: "unresolved" }
        ]
      });
      expect(await within(lines).findByText("Välk")).toBeTruthy();
      expect(within(lines).getByText("omna.")).toBeTruthy();
    });

    it("shows the corrections' history and starts a run from the reviewed transcript", async () => {
      answerAudioRun();
      const saved = {
        flow_run_id: "run-1",
        step_id: "step-1",
        created_at: "2026-10-21T09:00:00Z",
        updated_at: "2026-10-21T09:00:00Z",
        edited_by_principal_type: "user",
        schema_version: 3,
        segments_hash: "hash-1",
        stale: false,
        revision: 2,
        occurrences: [
          { segment_index: 1, char_start: 0, char_end: 4, original: "Tack", corrected: "Tackar" }
        ],
        speaker_edits: [],
        speaker_names: { SPEAKER_00: "Anna" }
      };
      state.routes[CORRECTIONS] = () => ({ body: [saved] });
      state.routes[
        "GET /api/v1/flows/{id}/runs/{run_id}/transcript-corrections/{step_id}/revisions"
      ] = () => ({
        body: {
          baseline: {
            revision: 0,
            occurrences_json: [],
            speaker_edits_json: [],
            speaker_names: {}
          },
          truncated: false,
          next_after_revision: null,
          items: [
            {
              id: "rev-2",
              correction_set_id: "set-1",
              created_at: "2026-10-21T09:00:00Z",
              edited_by_principal_type: "user",
              edited_by_user_id: "user-1",
              edited_by_service_id: null,
              flow_id: "flow-1",
              flow_run_id: "run-1",
              step_id: "step-1",
              tenant_id: "tenant-1",
              revision: 2,
              segments_hash: "hash-1",
              occurrences_json: [{}],
              speaker_edits_json: [],
              speaker_names: { SPEAKER_00: "Anna" }
            }
          ]
        }
      });
      const REGENERATE =
        "POST /api/v1/flows/{id}/runs/{run_id}/steps/{step_id}/transcript-regenerations/";
      state.routes[REGENERATE] = () => ({
        status: 201,
        body: {
          run: { ...makeRunSummary({ id: "run-2", status: "queued" }) },
          created: true,
          source_run_id: "run-1",
          correction_revision: 2,
          first_regenerated_step_id: "step-2"
        }
      });
      const { container } = renderRun(["flows_view", "flows_manage"]);
      await openTranscript();

      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_transcript_history_heading })
      );
      const history = await screen.findByRole("list", {
        name: messages.flow_transcript_history_heading
      });
      expect(within(history).getByText(/Version 2/)).toBeTruthy();
      expect(within(history).getByText(/· du$/)).toBeTruthy();
      expect(within(history).getByText("1 texträttning, 0 talarbyten, 1 namn")).toBeTruthy();
      await expectNoAxeViolations(container);

      fireEvent.click(screen.getByRole("button", { name: messages.flow_transcript_regenerate }));
      expect(await screen.findByText(messages.flow_transcript_regenerate_started)).toBeTruthy();
      const call = calls(REGENERATE)[0];
      expect(call?.init.body).toEqual({
        expected_run_revision: 3,
        expected_correction_revision: 2,
        segments_hash: "hash-1"
      });
      expect(
        (call?.init as { params?: { header?: Record<string, string> } }).params?.header?.[
          "Idempotency-Key"
        ]
      ).toBeTruthy();
      expect(
        screen
          .getByRole("link", { name: messages.flow_transcript_regenerate_open })
          .getAttribute("href")
      ).toBe("/spaces/space-1/flows/flow-1/runs/run-2");
    });

    it("stops following the run started from the transcript once it is gone", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      answerAudioRun();
      state.routes[CORRECTIONS] = () => ({
        body: [
          {
            flow_run_id: "run-1",
            step_id: "step-1",
            created_at: "2026-10-21T09:00:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            edited_by_principal_type: "user",
            schema_version: 3,
            segments_hash: "hash-1",
            stale: false,
            revision: 2,
            occurrences: [],
            speaker_edits: [],
            speaker_names: {}
          }
        ]
      });
      state.routes[
        "POST /api/v1/flows/{id}/runs/{run_id}/steps/{step_id}/transcript-regenerations/"
      ] = () => ({
        status: 201,
        body: {
          run: makeRunSummary({ id: "run-2", status: "queued" }),
          created: true,
          source_run_id: "run-1",
          correction_revision: 2,
          first_regenerated_step_id: "step-2"
        }
      });
      const answered = state.routes[STATUS]!;
      state.routes[STATUS] = (init: { params: { path: { run_id: string } } }) =>
        init.params.path.run_id === "run-2"
          ? { status: 404, body: { message: "Not found" } }
          : answered(init as never);
      const started = () =>
        calls(STATUS).filter(
          (call) =>
            (call.init as { params: { path: { run_id: string } } }).params.path.run_id === "run-2"
        );
      renderRun(["flows_view", "flows_manage"]);
      await openTranscript();

      fireEvent.click(
        await screen.findByRole("button", { name: messages.flow_transcript_regenerate })
      );
      expect(await screen.findByText(messages.flow_transcript_regenerate_started)).toBeTruthy();
      await waitFor(() => expect(started()).toHaveLength(1));
      await act(() => vi.advanceTimersByTimeAsync(30_000));
      expect(started()).toHaveLength(1);
    });

    it("shows a correction saved since the history was open when it opens again", async () => {
      answerAudioRun();
      const REVISIONS =
        "GET /api/v1/flows/{id}/runs/{run_id}/transcript-corrections/{step_id}/revisions";
      const set = (revision: number, occurrences: unknown) => ({
        flow_run_id: "run-1",
        step_id: "step-1",
        created_at: "2026-10-21T09:00:00Z",
        updated_at: "2026-10-21T09:00:00Z",
        edited_by_principal_type: "user",
        schema_version: 3,
        segments_hash: "hash-1",
        stale: false,
        revision,
        occurrences,
        speaker_edits: [],
        speaker_names: {}
      });
      const version = (revision: number) => ({
        id: `rev-${revision}`,
        correction_set_id: "set-1",
        created_at: "2026-10-21T09:00:00Z",
        edited_by_principal_type: "user",
        edited_by_user_id: "user-1",
        edited_by_service_id: null,
        flow_id: "flow-1",
        flow_run_id: "run-1",
        step_id: "step-1",
        tenant_id: "tenant-1",
        revision,
        segments_hash: "hash-1",
        occurrences_json: [],
        speaker_edits_json: [],
        speaker_names: {}
      });
      const versions = [version(1)];
      state.routes[CORRECTIONS] = () => ({ body: [set(1, [])] });
      state.routes[REVISIONS] = () => ({
        body: {
          baseline: {
            revision: 0,
            occurrences_json: [],
            speaker_edits_json: [],
            speaker_names: {}
          },
          truncated: false,
          next_after_revision: null,
          items: [...versions]
        }
      });
      state.routes[EDIT] = (init: { body: Record<string, unknown> }) => {
        versions.push(version(2));
        return { body: set(2, init.body.occurrences) };
      };
      renderRun(["flows_view", "flows_manage"]);
      await openTranscript();
      const toggle = await screen.findByRole("button", {
        name: messages.flow_transcript_history_heading
      });
      const history = () =>
        screen.findByRole("list", { name: messages.flow_transcript_history_heading });

      fireEvent.click(toggle);
      expect(within(await history()).getByText(/Version 1/)).toBeTruthy();
      fireEvent.click(toggle);

      const lines = screen.getByRole("list", { name: messages.flow_runs_transcript_lines });
      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      fireEvent.change(within(lines).getByLabelText("Texten på raden 1:05"), {
        target: { value: "Tack så mycket." }
      });
      fireEvent.click(
        within(lines).getByRole("button", { name: messages.flow_transcript_line_save })
      );
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_line_saved)
      );

      fireEvent.click(toggle);
      expect(await within(await history()).findByText(/Version 2/)).toBeTruthy();
      expect(calls(REVISIONS)).toHaveLength(2);
    });

    it("marks where more than one voice spoke and lets the reviewer decide the speaker", async () => {
      answerAudioRun();
      const source = state.routes[SOURCE]!({} as never).body as Record<string, unknown>;
      const segments = source.segments as Record<string, unknown>[];
      state.routes[SOURCE] = () => ({
        body: {
          ...source,
          speaker_review: {
            files: [
              {
                file_index: 0,
                overlap_detection: "available",
                overlaps: [{ id: "f:o1", start: 64, end: 67, detected_speaker_count: 2 }]
              }
            ]
          },
          segments: [
            segments[0],
            { ...segments[1], overlap_ids: ["f:o1"], speaker_attribution: "provisional" }
          ]
        }
      });
      let revision = 0;
      state.routes[EDIT] = (init: { body: Record<string, unknown> }) => {
        revision += 1;
        return {
          body: {
            flow_run_id: "run-1",
            step_id: "step-1",
            created_at: "2026-10-21T09:00:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            edited_by_principal_type: "user",
            schema_version: 3,
            segments_hash: "hash-1",
            stale: false,
            revision,
            occurrences: init.body.occurrences,
            speaker_edits: init.body.speaker_edits,
            speaker_names: init.body.speaker_names ?? {}
          }
        };
      };
      const { container } = renderRun(["flows_view", "flows_manage"]);
      await openTranscript();

      expect(
        await screen.findByText("Ett ställe med överlappande tal behöver kontrolleras")
      ).toBeTruthy();
      const places = screen.getByRole("list", { name: messages.flow_transcript_overlap_list });
      expect(within(places).getByText("2 röster")).toBeTruthy();
      const lines = screen.getByRole("list", { name: messages.flow_runs_transcript_lines });
      expect(within(lines).getByText(messages.flow_transcript_overlap_line)).toBeTruthy();
      expect(within(lines).getByText(messages.flow_transcript_speaker_unresolved)).toBeTruthy();
      await expectNoAxeViolations(container);

      fireEvent.click(within(places).getByRole("button", { name: "Gå till 1:04–1:07" }));
      expect(document.activeElement).toBe(
        within(lines).getByRole("button", { name: /^Spela från 1:05/ })
      );

      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      fireEvent.click(within(lines).getByRole("button", { name: "Behåll Talare 2 som talare" }));
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_speaker_confirmed)
      );
      expect(calls(EDIT)[0]?.init.body).toMatchObject({
        speaker_edits: [
          {
            segment_index: 1,
            char_start: null,
            original_speaker: "SPEAKER_01",
            speaker: "SPEAKER_01",
            decision: "confirmed"
          }
        ]
      });
      expect(await screen.findByText(messages.flow_transcript_overlap_done)).toBeTruthy();
      expect(within(lines).queryByText(messages.flow_transcript_speaker_unresolved)).toBeNull();
    });

    it("corrects the transcript inside a review of it, before approving", async () => {
      answerAudioRun();
      const waiting = makeRunSummary({ status: "awaiting_review", finished_at: null });
      state.routes[STATUS] = () => ({ body: waiting });
      state.routes[DETAIL] = () => ({ body: makeRunDetail({ ...waiting, result: null }) });
      state.routes[REVIEW] = () => ({
        body: makeCheckpoint({
          step_id: "step-1",
          step_order: 1,
          step_label: "Transkribera",
          current_payload_json: { text: "Välkomna. Tack." },
          original_payload_json: { text: "Välkomna. Tack." }
        })
      });
      state.routes[EDIT] = (init: { body: Record<string, unknown> }) => ({
        body: {
          flow_run_id: "run-1",
          step_id: "step-1",
          created_at: "2026-10-21T09:00:00Z",
          updated_at: "2026-10-21T09:00:00Z",
          edited_by_principal_type: "user",
          schema_version: 3,
          segments_hash: "hash-1",
          stale: false,
          revision: 1,
          occurrences: init.body.occurrences,
          speaker_edits: init.body.speaker_edits,
          speaker_names: init.body.speaker_names ?? {}
        }
      });
      const { container } = renderRun(["flows_view", "flows_manage"]);

      const panel = await screen.findByRole("region", { name: "Granska steg 1: Transkribera" });
      const lines = await within(panel).findByRole("list", {
        name: messages.flow_runs_transcript_lines
      });
      // The transcript shows once, in the review.
      expect(
        screen.getAllByRole("list", { name: messages.flow_runs_transcript_lines })
      ).toHaveLength(1);
      await expectNoAxeViolations(container);

      fireEvent.click(within(lines).getByRole("button", { name: "Rätta raden 1:05" }));
      fireEvent.change(within(lines).getByLabelText("Texten på raden 1:05"), {
        target: { value: "Tackar." }
      });
      // A change not saved holds the approval, and focus goes to it.
      for (const name of [
        messages.flow_runs_review_approve,
        messages.flow_run_extras_review_approve_only
      ]) {
        fireEvent.click(within(panel).getByRole("button", { name }));
        expect(
          await within(panel).findByText(messages.flow_transcript_review_unsaved)
        ).toBeTruthy();
        expect(document.activeElement).toBe(within(lines).getByLabelText("Texten på raden 1:05"));
      }
      expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_review_unsaved);
      expect(state.stub.calls.filter((call) => call.method === "POST")).toHaveLength(0);
      fireEvent.click(
        within(lines).getByRole("button", { name: messages.flow_transcript_line_save })
      );
      await waitFor(() =>
        expect(state.announce).toHaveBeenCalledWith(messages.flow_transcript_line_saved)
      );
      // The correction is the review's draft, which saves itself a moment later.
      await waitFor(() => expect(calls(EDIT)).toHaveLength(1), { timeout: 3_000 });
      expect(calls(EDIT)[0]?.init.body).toMatchObject({
        occurrences: [
          { segment_index: 1, char_start: 4, char_end: 5, original: ".", corrected: "ar." }
        ]
      });
      // Saved: the approval is no longer held.
      await waitFor(() =>
        expect(within(panel).queryByText(messages.flow_transcript_review_unsaved)).toBeNull()
      );
      expect(
        within(panel).getByRole("button", { name: messages.flow_runs_review_approve })
      ).toBeTruthy();
    });

    it("names the speakers in a review by number, shows the names as typed and plays a speaker from its name", async () => {
      answerAudioRun();
      // A name saved in the transcript wins over the one typed in the review.
      state.routes[CORRECTIONS] = () => ({
        body: [
          {
            flow_run_id: "run-1",
            step_id: "step-1",
            created_at: "2026-10-21T09:00:00Z",
            updated_at: "2026-10-21T09:00:00Z",
            edited_by_principal_type: "user",
            schema_version: 3,
            segments_hash: "hash-1",
            stale: false,
            revision: 1,
            occurrences: [],
            speaker_edits: [],
            speaker_names: { SPEAKER_01: "Bo Ek" }
          }
        ]
      });
      state.routes["POST /api/v1/flows/{id}/runs/{run_id}/input-files/{file_id}/signed-url/"] =
        () => ({
          body: {
            url: "http://backend:8000/api/v1/files/audio-1/download/?token=t0k3n",
            expires_at: "2026-10-21T10:00:00Z"
          }
        });
      const waiting = makeRunSummary({ status: "awaiting_review", finished_at: null });
      state.routes[STATUS] = () => ({ body: waiting });
      state.routes[DETAIL] = () => ({ body: makeRunDetail({ ...waiting, result: null }) });
      state.routes[REVIEW] = () => ({
        body: makeCheckpoint({
          step_label: "Namnge talare",
          output_type: "json",
          current_payload_json: {
            structured: {
              speakers: [
                { label: "SPEAKER_00", name: null, confidence: "low", evidence: "Hälsar" },
                { label: "SPEAKER_01", name: "Bo", confidence: "high", evidence: "" }
              ]
            }
          }
        })
      });
      const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      renderRun(["flows_view", "flows_manage"]);

      const panel = await screen.findByRole("region", { name: "Granska steg 2: Namnge talare" });
      const lines = await within(panel).findByRole("list", {
        name: messages.flow_runs_transcript_lines
      });
      // A speaker without a name is numbered, never shown by its internal label.
      const field = within(panel).getByLabelText<HTMLInputElement>(/^Namn för Talare 1/);
      expect(within(panel).getByText("Grund för förslaget: Hälsar")).toBeTruthy();
      expect(within(lines).getByText("Talare 1")).toBeTruthy();
      expect(panel.textContent).not.toContain("SPEAKER_0");

      // What the reviewer types shows in the transcript at once.
      fireEvent.change(field, { target: { value: "Anna" } });
      expect(within(lines).getByText("Anna")).toBeTruthy();
      expect(within(lines).queryByText("Talare 1")).toBeNull();
      expect(within(lines).getByText("Bo Ek")).toBeTruthy();

      // The name's own button plays the speaker through the transcript's one player.
      const names = within(panel.querySelector<HTMLElement>('[id$="-editor"]')!);
      fireEvent.click(names.getByRole("button", { name: "Lyssna på Bo" }));
      const audio = await within(panel).findByLabelText<HTMLAudioElement>(
        messages.flow_transcript_audio_label
      );
      fireEvent.loadedMetadata(audio);
      expect(audio.currentTime).toBe(64.5);
      expect(play).toHaveBeenCalled();
      fireEvent.click(names.getByRole("button", { name: "Lyssna på Anna" }));
      expect(audio.currentTime).toBe(0);
      expect(panel.querySelectorAll("audio")).toHaveLength(1);
      play.mockRestore();
    });

    it("lets only someone who may review name the speakers", async () => {
      answerAudioRun();
      renderRun(["flows_view", "flows_run"]);
      await transcriptLines();
      expect(screen.queryByLabelText("Namn för Talare 1")).toBeNull();
    });

    it.each([
      [1, messages.flow_runs_transcript_omitted],
      [2, messages.flow_runs_transcript_unavailable]
    ])("says why an omitted transcript (reason %i) has no lines", async (reason, text) => {
      answerAudioRun();
      state.routes[SOURCE] = () => ({
        body: {
          status: "omitted",
          run_id: "run-1",
          step_id: "step-1",
          attempt_no: 1,
          reason,
          bounds: { segments_bytes: 0, detail_bytes: 0, words_bytes: 0, segments_count: 0 }
        }
      });
      renderRun();
      await openTranscript();
      expect(await screen.findByText(text)).toBeTruthy();
      expect(screen.queryByRole("list", { name: messages.flow_runs_transcript_lines })).toBeNull();
    });
  });
});

describe("FlowRunPage on a phone", () => {
  it("opens the folded steps before focusing the failed step", async () => {
    setViewport("phone");
    const failed = makeRunSummary({ status: "failed" });
    answerRun(
      failed,
      makeRunDetail({
        ...failed,
        result: null,
        error: {
          schema_version: 1,
          code: "flow_step_timeout",
          message: "Step 2 exceeded its execution budget.",
          step_order: 2,
          details: null,
          retryable: false,
          consumer_action: null,
          user_action: null
        }
      })
    );
    renderRun();
    const showStep = await screen.findByRole("button", {
      name: messages.flow_run_show_failed_step
    });
    const steps = screen.getByRole("button", { name: messages.flow_runs_steps_heading });
    fireEvent.click(steps);
    expect(steps.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(showStep);
    expect(steps.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(
      screen.getByRole("article", { name: "Steg 2: Skriv svar" })
    );
  });

  it("shows the result first and folds the steps, what it was started with and what it used", async () => {
    setViewport("phone");
    answerRun(makeRunSummary());
    const { container } = renderRun();

    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(
      screen.getByRole("heading", { level: 2, name: messages.flow_runs_result_heading })
    ).toBeTruthy();
    // A tap away: closed until then.
    const steps = screen.getByRole("button", { name: messages.flow_runs_steps_heading });
    const input = screen.getByRole("button", { name: messages.flow_runs_form_answers_heading });
    const usage = screen.getByRole("button", { name: messages.flow_runs_usage_heading });
    const trace = screen.getByRole("button", { name: messages.flow_run_extras_trace_heading });
    for (const folded of [steps, input, usage, trace]) {
      expect(folded.getAttribute("aria-expanded")).toBe("false");
    }

    fireEvent.click(steps);
    expect(steps.getAttribute("aria-expanded")).toBe("true");
    expect(await screen.findByRole("article", { name: "Steg 1: Sammanfatta" })).toBeTruthy();
    expect(input.getAttribute("aria-expanded")).toBe("false");
    await expectNoAxeViolations(container);
  });

  it("keeps the steps open while the run progresses and finishes", async () => {
    setViewport("phone");
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun();
    expect(await screen.findByRole("article", { name: "Steg 1: Sammanfatta" })).toBeTruthy();
    const steps = screen.getByRole("button", { name: messages.flow_runs_steps_heading });
    expect(steps.getAttribute("aria-expanded")).toBe("true");
    answerRun(makeRunSummary({ revision: 3 }));
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    expect(await screen.findByText("Beslutet är fattat.")).toBeTruthy();
    expect(steps.getAttribute("aria-expanded")).toBe("true");
  });

  it("is the same page, still folded, when the phone is held sideways", async () => {
    setViewport("phone");
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    const steps = screen.getByRole("button", { name: messages.flow_runs_steps_heading });
    fireEvent.click(steps);
    expect(steps.getAttribute("aria-expanded")).toBe("true");

    // 844 px wide, but a phone in a hand: nothing remounts, so what is open stays open.
    act(() => setViewport({ width: 844, height: 390, pointer: "coarse" }));
    expect(screen.getByRole("button", { name: messages.flow_runs_steps_heading })).toBe(steps);
    expect(steps.getAttribute("aria-expanded")).toBe("true");
    // Still a phone's layout: the space's phone header stands in for the breadcrumbs.
    expect(screen.queryByRole("link", { name: "Flöden" })).toBeNull();
  });

  it("gives each fold its own heading, so what is inside does not read as part of the result", async () => {
    setViewport("phone");
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    fireEvent.click(screen.getByRole("button", { name: messages.flow_runs_steps_heading }));
    expect(
      screen.getByRole("heading", { level: 2, name: messages.flow_runs_steps_heading })
    ).toBeTruthy();
  });

  it("does not promise a result that will show when a failed run is done", async () => {
    setViewport("phone");
    const failed = makeRunSummary({ status: "failed" });
    answerRun(failed, makeRunDetail({ ...failed, result: null }));
    state.routes[GRAPH] = () => ({ body: firstStepFailed });
    state.routes[STEPS] = () => ({ body: [makeRunStep(1, { status: "failed" })] });
    renderRun();
    expect(await screen.findByText(messages.flow_runs_result_none_stopped)).toBeTruthy();
    expect(screen.queryByText(messages.flow_runs_result_pending)).toBeNull();
  });

  it("has no breadcrumbs, and keeps them from a tablet up", async () => {
    setViewport("phone");
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    expect(screen.queryByRole("link", { name: "Flöden" })).toBeNull();
    cleanup();

    setViewport("tablet-portrait");
    answerRun(makeRunSummary());
    renderRun();
    await screen.findByText("Beslutet är fattat.");
    expect(screen.getByRole("link", { name: "Flöden" })).toBeTruthy();
  });

  it("offers a new run, not a retry, when the first step failed and nothing can be reused", async () => {
    failedWith("flow_step_timeout", true, { step_order: 1 });
    state.routes[GRAPH] = () => ({ body: firstStepFailed });
    const { container } = renderRun();

    const again = await screen.findByRole("button", { name: messages.flow_runs_new_run });
    expect(again.getAttribute("data-variant")).toBe("primary");
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    await expectNoAxeViolations(container);

    fireEvent.click(again);
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  function answerDocumentFailure(flowVersion = 3, format: "document" | "file" = "document") {
    failedWith(
      "typed_io_empty_extraction",
      false,
      { step_order: 2, details: { tool_call_possible: true } },
      flowVersion
    );
    state.routes[GRAPH] = () => ({
      body: makeRunGraph([
        { order: 1, label: "Hämta", status: "completed" },
        { order: 2, label: "Läs", status: "failed" }
      ])
    });
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1),
        makeRunStep(2, {
          status: "failed",
          error_code: "typed_io_empty_extraction",
          document_text_missing: true,
          input_payload_json: {
            runtime_input: {
              input_format: format,
              document_text_missing: true,
              files: [{ id: "scan", has_text: false }]
            }
          },
          runtime_input_file_ids: ["letter", "scan"],
          runtime_input_files: [
            { file_id: "letter", name: "brev.pdf", mimetype: "application/pdf", has_text: null },
            { file_id: "scan", name: "kopia.pdf", mimetype: "application/pdf", has_text: false }
          ]
        })
      ]
    });
  }

  async function showRunningReader() {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeRunSummary({ status: "running", finished_at: null, revision: 2 });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    state.routes[GRAPH] = () => ({
      body: makeRunGraph([
        { order: 1, label: "Hämta", status: "completed" },
        { order: 2, label: "Läs", status: "running" }
      ])
    });
    state.routes[STEPS] = () => ({ body: [makeRunStep(1), makeRunStep(2, { status: "running" })] });
    renderRun();
    await screen.findByText(messages.flow_runs_result_pending);
  }

  it("waits for the failed attempt before offering to retry the previous inputs", async () => {
    await showRunningReader();
    answerDocumentFailure();
    const release = holdAnswers(STEPS);
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    await screen.findByText(messages.flow_error_typed_io_empty_extraction);
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flow_runs_new_run })).toBeNull();
    release();
    await screen.findByText(messages.flow_run_change_document);
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    expect(screen.getByRole("button", { name: messages.flow_runs_new_run })).toBeTruthy();
  });

  it("keeps a new run available while a failed read waits to try again", async () => {
    answerDocumentFailure();
    state.routes[DETAIL] = () => ({ status: 503, body: { message: "Busy" } });
    renderRun(undefined, undefined, { retry: 3, retryDelay: 60_000 });
    await screen.findByRole("button", { name: messages.flow_runs_new_run });
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    expect(calls(DETAIL)).toHaveLength(1);
  });

  it.each([STEPS, DETAIL])(
    "keeps retry unavailable when the previous %s is still shown after a failed refresh",
    async (route) => {
      await showRunningReader();
      answerDocumentFailure();
      state.routes[route] = () => ({ status: 503, body: { message: "Busy" } });
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      await screen.findByText(messages.query_error_refresh_title);
      expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
      expect(screen.queryByText(messages.flow_runs_result_pending)).toBeNull();
      if (route === DETAIL) {
        expect(screen.getByText(messages.flow_runs_detail_failed)).toBeTruthy();
      } else {
        fireEvent.click(screen.getByRole("button", { name: messages.flow_run_show_failed_step }));
        expect(document.activeElement).toBe(screen.getByRole("article", { name: "Steg 2: Läs" }));
      }
      expect(
        screen
          .getByRole("button", { name: messages.flow_runs_new_run })
          .getAttribute("data-variant")
      ).toBe("primary");

      answerDocumentFailure();
      fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
      await screen.findByText(messages.flow_run_change_document);
      expect(screen.queryByText(messages.query_error_refresh_title)).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    }
  );

  it("offers a new run to change the document on a verified failure and keeps the tool warning", async () => {
    setViewport("phone");
    answerDocumentFailure();
    const { container } = renderRun();
    const again = await screen.findByRole("button", { name: messages.flow_runs_new_run });
    expect(again.getAttribute("data-variant")).toBe("primary");
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    expect(screen.getByText(messages.flow_run_document_text_failure)).toBeTruthy();
    expect(screen.getByText(messages.flow_run_change_document)).toBeTruthy();
    expect(screen.getByText(messages.flow_run_earlier_steps_repeat)).toBeTruthy();
    expect(screen.getByText(messages.flow_run_extras_failure_tool_may_have_acted)).toBeTruthy();
    await expectNoAxeViolations(container);
    fireEvent.click(again);
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(calls("POST /api/v1/flows/{id}/runs/{run_id}/retry/")).toHaveLength(0);
  });

  it("keeps the document diagnosis after republication and offers the current version", async () => {
    answerDocumentFailure(2);
    renderRun();
    await screen.findByText(messages.flow_runs_retry_version_changed);
    await screen.findByText(messages.flow_run_document_text_failure);
    expect(screen.getByText(messages.flow_run_change_document)).toBeTruthy();
    expect(screen.getByRole("button", { name: messages.flow_runs_new_run })).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
  });

  it("names the failed file in a per-source run without guessing about other files", async () => {
    answerDocumentFailure(3, "file");
    renderRun();
    await screen.findByText(messages.flow_run_document_text_failure);
    expect(screen.getByText(messages.flow_run_change_document)).toBeTruthy();
    expect(screen.getByRole("button", { name: messages.flow_runs_new_run })).toBeTruthy();
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    const scan = await screen.findByText("kopia.pdf");
    expect(scan.closest("li")?.textContent).toContain(messages.flow_run_document_text_missing);
    expect(screen.getByText("brev.pdf").closest("li")?.textContent).not.toContain(
      messages.flow_run_document_text_missing
    );
    expect(screen.queryByText(messages.flow_run_document_text_found)).toBeNull();
  });

  it("explains the document failure without suggesting an action to a viewer", async () => {
    answerDocumentFailure();
    renderRun(["flows_view"]);
    await screen.findByText(messages.flow_run_document_text_failure);
    expect(screen.queryByText(messages.flow_run_change_document)).toBeNull();
    expect(screen.queryByText(messages.flow_run_earlier_steps_repeat)).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flow_runs_new_run })).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
  });

  function failHttp(firstStatus: "completed" | null) {
    failedWith("typed_io_http_non_success", false, { step_order: 2 });
    state.routes[GRAPH] = () => ({
      body: makeRunGraph([
        { order: 1, label: "Hämta", status: firstStatus },
        { order: 2, label: "Läs", status: "failed" }
      ])
    });
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1),
        makeRunStep(2, { status: "failed", error_code: "typed_io_http_non_success" })
      ]
    });
  }

  it.each([STEPS, DETAIL])(
    "can retry a later HTTP failure when %s cannot refresh",
    async (unavailable) => {
      await showRunningReader();
      failHttp("completed");
      state.routes[unavailable] = () => ({ status: 503, body: { message: "Busy" } });
      const release = holdAnswers(unavailable === DETAIL ? STEPS : DETAIL);
      const retryRoute = "POST /api/v1/flows/{id}/runs/{run_id}/retry/";
      state.routes[retryRoute] = () => ({
        status: 201,
        body: { created: true, first_executed_step_order: 2, run: makeRunSummary({ id: "run-2" }) }
      });
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      await screen.findByText(messages.query_error_refresh_title);
      expect(screen.queryByRole("button", { name: messages.flow_runs_new_run })).toBeNull();
      expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();

      release();
      const retry = await screen.findByRole("button", { name: messages.flow_runs_retry });
      expect(retry.getAttribute("data-variant")).toBe("primary");
      fireEvent.click(retry);
      await waitFor(() => expect(calls(retryRoute)).toHaveLength(1));
    }
  );

  it("keeps the retry button in place while rechecking unavailable details", async () => {
    await showRunningReader();
    failHttp("completed");
    state.routes[DETAIL] = () => ({ status: 503, body: { message: "Busy" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const retry = await screen.findByRole("button", { name: messages.flow_runs_retry });

    const release = holdAnswers(DETAIL);
    const reads = calls(DETAIL).length;
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
    await waitFor(() => expect(calls(DETAIL).length).toBeGreaterThan(reads));
    expect(retry.isConnected).toBe(true);
    release();
  });

  it("does not infer retry from the graph alone when both reads fail", async () => {
    await showRunningReader();
    failHttp("completed");
    for (const route of [DETAIL, STEPS]) {
      state.routes[route] = () => ({ status: 503, body: { message: "Busy" } });
    }
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    await screen.findByRole("button", { name: messages.flow_runs_new_run });
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
  });

  it("does not infer a reusable first step from a previous result when the graph lacks a status", async () => {
    await showRunningReader();
    failHttp(null);
    state.routes[STEPS] = () => ({ status: 503, body: { message: "Busy" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    await screen.findByText(messages.query_error_refresh_title);
    await screen.findByRole("button", { name: messages.flow_runs_new_run });
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
  });

  it("restores retry after a successful refresh for the same error without document evidence", async () => {
    await showRunningReader();
    failedWith("typed_io_empty_extraction", false, { step_order: 2 });
    state.routes[STEPS] = () => ({ status: 503, body: { message: "Busy" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    await screen.findByText(messages.query_error_refresh_title);
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();

    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1),
        makeRunStep(2, { status: "failed", error_code: "typed_io_empty_extraction" })
      ]
    });
    fireEvent.click(screen.getByRole("button", { name: messages.flow_run_more_refresh }));
    const retry = await screen.findByRole("button", { name: messages.flow_runs_retry });
    expect(retry.getAttribute("data-variant")).toBe("primary");
    expect(screen.queryByText(messages.flow_run_change_document)).toBeNull();
  });

  it("suggests checking a document when an older run has no text marker", async () => {
    failedWith("typed_io_empty_extraction", false, {
      step_order: 2,
      user_action: "Check the input."
    });
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1),
        makeRunStep(2, {
          status: "failed",
          error_code: "typed_io_empty_extraction",
          input_payload_json: { runtime_input: { input_format: "document" } }
        })
      ]
    });
    renderRun();

    await screen.findByRole("button", { name: messages.flow_runs_retry });
    expect(screen.getByText(/markera och kopiera texten/)).toBeTruthy();
    expect(screen.queryByText(messages.flow_run_document_text_failure)).toBeNull();
    expect(screen.queryByText(messages.flow_run_change_document)).toBeNull();
  });

  it("leads with the retry when the error's code is not retryable: that says nothing about the same error", async () => {
    // A 503 from a service ends with retryable false, yet running again may well succeed.
    failedWith("typed_io_http_non_success", false, { step_order: 2 });
    renderRun();

    const retry = await screen.findByRole("button", { name: messages.flow_runs_retry });
    expect(retry.getAttribute("data-variant")).toBe("primary");
    expect(
      screen.getByRole("button", { name: messages.flow_runs_new_run }).getAttribute("data-variant")
    ).toBe("secondary");
    expect(
      screen
        .getByRole("button", { name: messages.flow_run_show_failed_step })
        .getAttribute("data-variant")
    ).toBe("secondary");
  });

  it("offers a new run of a cancelled run", async () => {
    const cancelled = makeRunSummary({ status: "cancelled" });
    answerRun(cancelled, makeRunDetail({ ...cancelled, result: null }));
    renderRun();

    expect(
      (await screen.findByRole("button", { name: messages.flow_runs_new_run })).getAttribute(
        "data-variant"
      )
    ).toBe("primary");
  });

  it("says the flow is not published instead of offering to run it again", async () => {
    failedWith("flow_step_timeout", true);
    const queryClient = testQueryClient();
    queryClient.setQueryData(flowKeys.flow("flow-1"), makeFlow({ published_version: null }));
    queryClient.setQueryData(["spaces", "space-1"], makeSpace({}));
    renderInApp(
      <Suspense>
        <FlowRunPage flowId="flow-1" runId="run-1" />
      </Suspense>,
      { queryClient, appContext: testAppContext({ permissions: ["flows_view", "flows_run"] }) }
    );

    expect(await screen.findByText(messages.flow_runs_not_published)).toBeTruthy();
    expect(screen.queryByText(messages.flow_runs_retry_version_changed)).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flow_runs_new_run })).toBeNull();
    expect(screen.queryByRole("button", { name: messages.flow_runs_retry })).toBeNull();
    // Running again is not possible: no word on whether it would help.
    expect(screen.queryByText(messages.flow_run_extras_failure_retryable)).toBeNull();
  });

  it("names the step that finished when a failed run has no final result", async () => {
    failedWith("flow_step_timeout", true, { step_order: 2 });
    state.routes[GRAPH] = () => ({
      body: makeRunGraph([
        { order: 1, label: "Sammanfatta", status: "completed" },
        { order: 2, label: "Skriv svar", status: "failed" }
      ])
    });
    renderRun();

    const result = await resultSection();
    expect(
      await result.findByText(messages.flow_runs_result_none_after_step.replace("{order}", "1"))
    ).toBeTruthy();
  });

  it("says the failure once: the failed step's card does not repeat the run's sentence", async () => {
    failedWith("flow_step_timeout", true, { step_order: 2 });
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1),
        makeRunStep(2, {
          status: "failed",
          error_code: "flow_step_timeout",
          output_payload_json: null
        })
      ]
    });
    renderRun();

    const card = await screen.findByRole("article", { name: "Steg 2: Skriv svar" });
    expect(screen.getAllByText(messages.flow_error_flow_step_timeout)).toHaveLength(1);
    expect(within(card).queryByText(messages.flow_error_flow_step_timeout)).toBeNull();
  });

  it("warns on a finished run whose uploaded file had no readable text", async () => {
    answerRun(makeRunSummary());
    state.routes[STEPS] = () => ({
      body: [
        makeRunStep(1, {
          diagnostics: [
            {
              code: "runtime_input_source_text_unavailable",
              message: "[no readable text extracted]",
              severity: "warning"
            }
          ]
        }),
        makeRunStep(2)
      ]
    });
    const { container } = renderRun();

    expect(await screen.findByText(messages.flow_runs_input_loss_title)).toBeTruthy();
    expect(
      screen.getAllByText(messages.flow_step_warning_runtime_input_source_text_unavailable).length
    ).toBeGreaterThan(0);
    expect(screen.queryByText("[no readable text extracted]")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("asks before cancelling with a confirm that says what it does, beside one to keep going", async () => {
    const running = makeRunSummary({ status: "running", finished_at: null });
    answerRun(running, makeRunDetail({ ...running, result: null }));
    renderRun();

    fireEvent.click(await screen.findByRole("button", { name: messages.flow_runs_cancel }));
    const dialog = await screen.findByRole("alertdialog", {
      name: messages.flow_runs_cancel_title
    });
    expect(
      within(dialog).getByRole("button", { name: messages.flow_runs_cancel_confirm })
    ).toBeTruthy();
    expect(
      within(dialog).getByRole("button", { name: messages.flow_runs_cancel_keep })
    ).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: messages.cancel })).toBeNull();
  });
});
