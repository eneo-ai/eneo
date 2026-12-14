// @vitest-environment jsdom
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import messages from "@/lib/i18n/messages/sv.json";
import { toast } from "@/lib/toast";
import { expectNoAxeViolations } from "@/test/axe";
import { renderInApp, testAppContext } from "@/test/render";
import type { ToolCallRecord } from "@/features/chat/side-panel/message-tool-calls";
import { makeFlow } from "../editor/testing/fixtures";
import { makeRunDetail, makeRunGraph, makeRunSummary } from "../runs/run-fixtures";
import { runKeys, type RunDetail, type RunSummary } from "../runs/runs-api";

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

import { FlowRunCard, flowRunCardFor, startedRunId } from "./flow-run-card";

const STATUS = "GET /api/v1/flows/{id}/runs/{run_id}/status/";
const GRAPH = "GET /api/v1/flows/{id}/graph/";
const DETAIL = "GET /api/v1/flows/{id}/runs/{run_id}/";

function answerRun(
  summary: RunSummary,
  steps: { order: number; label: string; status: string | null }[],
  detail: RunDetail = makeRunDetail(summary)
) {
  state.routes[STATUS] = () => ({ body: summary });
  state.routes[GRAPH] = () => ({ body: makeRunGraph(steps) });
  state.routes[DETAIL] = () => ({ body: detail });
}

function calls(route: string) {
  return state.stub.calls.filter((call) => `${call.method} ${call.path}` === route);
}

const flow = makeFlow({ name: "Förslagstest A", published_version: 3 });

function renderCard() {
  return renderInApp(<FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" />);
}

function runFlowCall(overrides: Partial<ToolCallRecord> = {}): ToolCallRecord {
  return {
    toolCallId: "call-1",
    toolName: "run_flow",
    state: "output-available",
    input: {},
    serverName: "flows",
    title: null,
    purpose: null,
    isInternal: true,
    isBundled: false,
    appView: null,
    approved: true,
    resultStatus: "succeeded",
    generatedFileIds: [],
    structuredContent: { flow_id: "flow-1", run_id: "run-1" },
    part: {
      type: "dynamic-tool",
      toolName: "run_flow",
      toolCallId: "call-1",
      state: "output-available",
      input: {},
      output: {}
    },
    ...overrides
  };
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

describe("startedRunId", () => {
  it("names the run a retry_run call started too", () => {
    expect(startedRunId(runFlowCall({ toolName: "retry_run" }))).toBe("run-1");
  });

  it("names the run a run_flow call of the flow chat started, and nothing else", () => {
    expect(startedRunId(runFlowCall())).toBe("run-1");
    // Another tool of the flows server, a run_flow of an external server
    // named "flows", and a call without the run's id give no card.
    expect(startedRunId(runFlowCall({ toolName: "read_run" }))).toBeNull();
    expect(startedRunId(runFlowCall({ isInternal: false }))).toBeNull();
    expect(startedRunId(runFlowCall({ structuredContent: null }))).toBeNull();
    expect(flowRunCardFor(runFlowCall({ toolName: "read_flow" }), flow, "space-1")).toBeNull();
  });
});

describe("FlowRunCard", () => {
  it("shows a run under way step by step, with the way to it and to cancel it", async () => {
    answerRun(makeRunSummary({ status: "running", finished_at: null }), [
      { order: 1, label: "Sammanfatta", status: "completed" },
      { order: 2, label: "Skriv svar", status: "running" }
    ]);
    renderCard();
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    expect(await within(card).findByText(messages.flow_runs_status_running)).toBeTruthy();
    expect(within(card).getByText("Steg 2 av 2")).toBeTruthy();
    expect(within(card).getByText("Steg 2: Skriv svar")).toBeTruthy();
    expect(within(card).getByText(messages.flow_runs_step_status_completed)).toBeTruthy();
    expect(
      (
        within(card).getByRole("link", { name: "Öppna körningen" }) as HTMLAnchorElement
      ).getAttribute("href")
    ).toBe("/spaces/space-1/flows/flow-1/runs/run-1");
    expect(within(card).getByRole("button", { name: messages.flow_runs_cancel })).toBeTruthy();
    // The audited detail is not read while the run moves.
    expect(calls(DETAIL)).toHaveLength(0);
  });

  it("says why cancelling failed, with the error id for support", async () => {
    const error = vi.spyOn(toast, "error");
    onTestFinished(() => error.mockRestore());
    answerRun(makeRunSummary({ status: "running", finished_at: null }), [
      { order: 1, label: "Sammanfatta", status: "running" }
    ]);
    state.routes["POST /api/v1/flows/{id}/runs/{run_id}/cancel/"] = () => ({
      status: 500,
      body: { message: "An unexpected error occurred.", error_id: "err-1" }
    });
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: messages.flow_runs_cancel }));
    const dialog = await screen.findByRole("alertdialog", {
      name: messages.flow_runs_cancel_title
    });
    fireEvent.click(
      within(dialog).getByRole("button", { name: messages.flow_runs_cancel_confirm })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(messages.flow_runs_cancel_failed, {
        description: `${messages.error_occurred} · ${messages.error_id}: err-1`
      })
    );
  });

  it("stops following a run under way once it is gone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerRun(makeRunSummary({ status: "running", finished_at: null }), [
      { order: 1, label: "Sammanfatta", status: "running" }
    ]);
    renderCard();
    await screen.findByText(messages.flow_runs_status_running);

    state.routes[STATUS] = () => ({ status: 404, body: { message: "Not found" } });
    await act(() => vi.advanceTimersByTimeAsync(2_100));
    const reads = calls(STATUS).length;
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(calls(STATUS)).toHaveLength(reads);
  });

  it.each([STATUS, DETAIL])(
    "hides the whole card after a 403 then a 503 from %s until that read succeeds",
    async (route) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const summary = makeRunSummary();
      const steps = [{ order: 1, label: "Sammanfatta", status: "completed" }];
      answerRun(summary, steps);
      const { queryClient } = renderCard();
      const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
      expect(await within(card).findByText("Beslutet är fattat.")).toBeTruthy();

      within(card).getByRole("button", { name: messages.copy }).focus();
      // The revision stays the same, so the failed refetches still have cached data.
      async function refresh() {
        await act(async () => {
          await queryClient.invalidateQueries({ queryKey: runKeys.run("flow-1", "run-1") });
          await vi.advanceTimersByTimeAsync(10);
        });
      }
      for (const status of [403, 503]) {
        state.routes[route] = () => ({ status, body: { message: "Unavailable" } });
        await refresh();
        expect(document.activeElement).toBe(card);
        expect(within(card).getByRole("alert")).toBeTruthy();
        expect(within(card).getByText(messages.permission_denied)).toBeTruthy();
        expect(within(card).queryByText("Beslutet är fattat.")).toBeNull();
        expect(within(card).queryByText(messages.flow_runs_status_completed)).toBeNull();
        expect(within(card).queryByText(/Version 3/)).toBeNull();
        expect(within(card).queryByRole("button", { name: messages.copy })).toBeNull();
        expect(within(card).queryByRole("link")).toBeNull();
      }
      expect(calls(route)).toHaveLength(3);

      answerRun(
        summary,
        steps,
        makeRunDetail({ ...summary, result: { kind: "inline_text", text: "Ett nytt svar." } })
      );
      await refresh();
      expect(within(card).getByText("Ett nytt svar.")).toBeTruthy();
      expect(within(card).queryByRole("alert")).toBeNull();
      expect(within(card).getByRole("button", { name: messages.copy })).toBeTruthy();
    }
  );

  it("stops at a finished run whose result is still being sent: its page follows that", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answerRun(
      makeRunSummary({
        result_delivery: {
          id: "delivery-1",
          step_id: "step-1",
          step_order: 1,
          attempt_no: 1,
          delivery_status: "pending",
          delivery_attempts: 0,
          next_delivery_at: null,
          delivered_at: null,
          dead_lettered_at: null,
          created_at: "2026-10-21T08:01:07Z",
          updated_at: "2026-10-21T08:01:07Z",
          state: "sending"
        }
      }),
      [{ order: 1, label: "Skicka", status: "completed" }]
    );
    renderCard();
    await screen.findByText(messages.flow_runs_status_completed);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect([calls(STATUS).length, calls(GRAPH).length]).toEqual([1, 1]);
  });

  it("shows a finished run's result, with a copy and the way to the whole run", async () => {
    answerRun(makeRunSummary(), [
      { order: 1, label: "Sammanfatta", status: "completed" },
      { order: 2, label: "Skriv svar", status: "completed" }
    ]);
    const { container } = renderCard();
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    expect(await within(card).findByText("Beslutet är fattat.")).toBeTruthy();
    expect(within(card).getByText(messages.flow_runs_status_completed)).toBeTruthy();
    expect(within(card).getByText(/Version 3 · 2 steg · .* · .*token/)).toBeTruthy();
    expect(within(card).getByRole("button", { name: messages.copy })).toBeTruthy();
    expect(within(card).getByRole("link", { name: "Visa hela körningen" })).toBeTruthy();
    expect(within(card).queryByRole("button", { name: messages.flow_runs_cancel })).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("keeps a finished run's result when reading it again after it moved fails, and retries it", async () => {
    const steps = [{ order: 1, label: "Sammanfatta", status: "completed" }];
    answerRun(makeRunSummary(), steps);
    const { container, queryClient } = renderCard();
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    expect(await within(card).findByText("Beslutet är fattat.")).toBeTruthy();
    expect(within(card).getByText(/Version 3 · 1 steg · .* · .*token/)).toBeTruthy();

    // The run settled again under a newer version; its detail cannot be read.
    const moved = makeRunSummary({ revision: 4 });
    answerRun(moved, steps);
    state.routes[DETAIL] = () => ({
      status: 503,
      body: { message: "Busy", code: "service_unavailable" }
    });
    await act(() =>
      queryClient.invalidateQueries({ queryKey: runKeys.progress("flow-1", "run-1") })
    );
    await waitFor(() => expect(calls(DETAIL)).toHaveLength(2));
    expect(await within(card).findByText(messages.query_error_refresh_title)).toBeTruthy();
    expect(within(card).getByText("Beslutet är fattat.")).toBeTruthy();
    expect(within(card).getByText(/Version 3 · 1 steg · .* · .*token/)).toBeTruthy();
    await expectNoAxeViolations(container);

    // A retry that answers shows the run as it is now.
    answerRun(
      moved,
      steps,
      makeRunDetail({ ...moved, result: { kind: "inline_text", text: "Ett nytt svar." } })
    );
    fireEvent.click(
      within(card).getByRole("button", {
        name: messages.query_error_retry_named.replace(
          "{section}",
          messages.query_error_refresh_title
        )
      })
    );
    expect(await within(card).findByText("Ett nytt svar.")).toBeTruthy();
    expect(within(card).queryByText("Beslutet är fattat.")).toBeNull();
    expect(within(card).queryByText(messages.query_error_refresh_title)).toBeNull();
    expect(calls(DETAIL)).toHaveLength(3);
  });

  it("says why a run failed, naming the step", async () => {
    const summary = makeRunSummary({ status: "failed" });
    answerRun(
      summary,
      [
        { order: 1, label: "Sammanfatta", status: "completed" },
        { order: 2, label: "Skriv svar", status: "failed" }
      ],
      makeRunDetail({
        ...summary,
        result: null,
        error: {
          code: "flow_step_timeout",
          message: "Step timed out.",
          retryable: true,
          step_order: 2,
          user_action: null,
          consumer_action: null,
          details: { phase: "provider_request" }
        } as RunDetail["error"]
      })
    );
    renderCard();
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    expect(await within(card).findByText(messages.flow_runs_failed_title)).toBeTruthy();
    expect(within(card).getByText(messages.flow_runs_status_failed)).toBeTruthy();
    await waitFor(() => expect(within(card).getByText(/Skriv svar/)).toBeTruthy());
    expect(within(card).queryByRole("button", { name: messages.copy })).toBeNull();
  });

  it("offers to explain a failure and to improve from a run, as prepared requests", async () => {
    const summary = makeRunSummary({ status: "failed" });
    answerRun(
      summary,
      [{ order: 1, label: "Skriv svar", status: "failed" }],
      makeRunDetail({
        ...summary,
        result: null,
        error: {
          code: "flow_step_timeout",
          message: "Step timed out.",
          retryable: true,
          step_order: 1,
          user_action: null,
          consumer_action: null,
          details: {}
        } as RunDetail["error"]
      })
    );
    const onAskChat = vi.fn();
    renderInApp(
      <FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" onAskChat={onAskChat} />
    );
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    await within(card).findByText(messages.flow_runs_failed_title);
    expect(within(card).queryByRole("button", { name: "Försök igen" })).toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: "Förklara felet" }));
    expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("run-1"));
    expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("Förklara varför"));
    fireEvent.click(within(card).getByRole("button", { name: "Förbättra utifrån körningen" }));
    expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("Förbättra flödet"));
    expect(onAskChat).toHaveBeenCalledTimes(2);
  });

  it.each([
    { reason: "a reusable first step", offer: true },
    { reason: "an unpublished flow", version: null },
    { reason: "an older version", version: 4 },
    { reason: "another starter", otherStarter: true },
    { reason: "no right to run the flow", denied: true },
    { reason: "a possible side effect", mayHaveActed: true },
    { reason: "a non-retryable error", permanent: true },
    { reason: "no completed step", firstFailed: true }
  ])(
    "checks retry eligibility for $reason",
    async ({ version = 3, offer, otherStarter, denied, mayHaveActed, permanent, firstFailed }) => {
      const summary = makeRunSummary({ status: "failed" });
      if (otherStarter && summary.started_by) summary.started_by.id = "user-2";
      answerRun(
        summary,
        firstFailed
          ? [{ order: 1, label: "Läs", status: "failed" }]
          : [
              { order: 1, label: "Läs", status: "completed" },
              { order: 2, label: "Skriv", status: "failed" }
            ],
        makeRunDetail({
          ...summary,
          result: null,
          error: {
            code: "flow_step_timeout",
            message: "Step timed out.",
            retryable: !permanent,
            step_order: firstFailed ? 1 : 2,
            user_action: null,
            consumer_action: null,
            details: mayHaveActed ? { tool_call_possible: true } : {}
          } as RunDetail["error"]
        })
      );
      const onAskChat = vi.fn();
      renderInApp(
        <FlowRunCard
          flow={{
            ...flow,
            published_version: version,
            permissions: { ...flow.permissions, can_run: !denied }
          }}
          runId="run-1"
          spaceRouteId="space-1"
          onAskChat={onAskChat}
        />,
        { appContext: testAppContext({ permissions: ["flows_run"] }) }
      );
      await screen.findByText(messages.flow_runs_failed_title);
      const button = screen.queryByRole("button", { name: "Försök igen" });
      expect(Boolean(button)).toBe(Boolean(offer));
      expect(onAskChat).not.toHaveBeenCalled();
      if (button) {
        fireEvent.click(button);
        expect(onAskChat).toHaveBeenCalledWith(expect.stringContaining("Starta om den"));
      }
    }
  );

  it("offers to correct the result while the run waits for review, and to say it is wrong once it ended", async () => {
    answerRun(makeRunSummary({ status: "awaiting_review", finished_at: null }), [
      { order: 1, label: "Skriv svar", status: "completed" }
    ]);
    const onAskChat = vi.fn();
    renderInApp(
      <FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" onAskChat={onAskChat} />
    );
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    expect(await within(card).findByText(messages.flow_runs_status_awaiting_review)).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Rätta resultatet" }));
    expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("Läs granskningen"));
    expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("run-1"));
    // The review, not the ended run's paths: nothing to explain or improve yet.
    expect(within(card).queryByRole("button", { name: "Resultatet blev fel" })).toBeNull();
    expect(within(card).queryByRole("button", { name: "Förbättra utifrån körningen" })).toBeNull();
    cleanup();
    answerRun(makeRunSummary(), [{ order: 1, label: "Skriv svar", status: "completed" }]);
    renderInApp(
      <FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" onAskChat={onAskChat} />
    );
    const ended = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    fireEvent.click(await within(ended).findByRole("button", { name: "Resultatet blev fel" }));
    expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("kommande körningar"));
    expect(within(ended).queryByRole("button", { name: "Rätta resultatet" })).toBeNull();
  });

  it("offers no explanation for a run that completed, and nothing without a chat to ask", async () => {
    answerRun(makeRunSummary(), [{ order: 1, label: "Sammanfatta", status: "completed" }]);
    const onAskChat = vi.fn();
    renderInApp(
      <FlowRunCard flow={flow} runId="run-1" spaceRouteId="space-1" onAskChat={onAskChat} />
    );
    const card = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    expect(
      await within(card).findByRole("button", { name: "Förbättra utifrån körningen" })
    ).toBeTruthy();
    expect(within(card).queryByRole("button", { name: "Förklara felet" })).toBeNull();
    cleanup();
    answerRun(makeRunSummary(), [{ order: 1, label: "Sammanfatta", status: "completed" }]);
    renderCard();
    const plain = await screen.findByRole("region", { name: "Körning av Förslagstest A" });
    await within(plain).findByText("Beslutet är fattat.");
    expect(within(plain).queryByRole("button", { name: "Förbättra utifrån körningen" })).toBeNull();
  });
});
