import { describe, expect, it } from "vitest";
import { runActions } from "./run-actions";
import { makeRunStep, makeRunSummary } from "./run-fixtures";
import type { RunError } from "./runs-api";

const person = { canRun: true, userId: "user-1", publishedVersion: 3 };
const failed = makeRunSummary({ status: "failed", flow_version: 3 });
const firstDone = [
  { order: 1, status: "completed" },
  { order: 2, status: "failed" }
];
const firstFailed = [
  { order: 1, status: "failed" },
  { order: 2, status: null }
];

describe("runActions", () => {
  it("offers a retry only when the core has a completed first step to reuse", () => {
    expect(runActions(failed, person, { steps: firstDone })).toMatchObject({
      retry: true,
      newRun: true,
      primary: "retry"
    });
    expect(runActions(failed, person, { steps: firstFailed })).toMatchObject({
      retry: false,
      heldBack: null,
      newRun: true,
      primary: "new_run"
    });
    // The runs list has no step data: the run's page decides.
    expect(runActions(failed, person, null).retry).toBe(false);
  });

  it("requires the same failed step and code before recommending a different document", () => {
    const error: RunError = {
      code: "typed_io_empty_extraction",
      message: "technical",
      step_order: 2,
      retryable: false
    };
    const result = makeRunStep(2, {
      status: "failed",
      error_code: error.code,
      document_text_missing: true
    });
    const steps = [firstDone[0]!, { order: 2, status: "failed", result }];
    for (const mismatch of [
      { step_id: "another" },
      { step_order: 1 },
      { code: "flow_step_timeout" as const }
    ]) {
      expect(runActions(failed, person, { steps, error: { ...error, ...mismatch } })).toMatchObject(
        {
          primary: "retry",
          documentTextMissing: false
        }
      );
    }
    expect(runActions(failed, { ...person, publishedVersion: 4 }, { steps, error })).toMatchObject({
      heldBack: "version_changed",
      primary: "new_run",
      retry: false,
      documentTextMissing: true
    });
    expect(runActions(failed, { ...person, canRun: false }, { steps, error })).toMatchObject({
      primary: null,
      retry: false,
      documentTextMissing: true
    });
  });

  it("offers a new run of a cancelled run, and nothing to run again while the flow is unpublished", () => {
    const cancelled = makeRunSummary({ status: "cancelled", flow_version: 3 });
    expect(runActions(cancelled, person, { steps: firstDone })).toMatchObject({
      retry: false,
      newRun: true,
      cancel: false,
      primary: "new_run"
    });
    for (const run of [cancelled, failed]) {
      expect(
        runActions(run, { ...person, publishedVersion: null }, { steps: firstDone })
      ).toMatchObject({ retry: false, newRun: false, heldBack: "unpublished", primary: null });
    }
  });

  it("says a run of an earlier version cannot be retried, and still offers a new run", () => {
    const earlier = makeRunSummary({ status: "failed", flow_version: 2 });
    expect(runActions(earlier, person, { steps: firstDone })).toMatchObject({
      retry: false,
      heldBack: "version_changed",
      newRun: true,
      primary: "new_run"
    });
  });

  it("offers nothing to someone who may not run the flow", () => {
    expect(runActions(failed, { ...person, canRun: false }, { steps: firstDone })).toMatchObject({
      retry: false,
      newRun: false,
      heldBack: null,
      primary: null
    });
  });
});
