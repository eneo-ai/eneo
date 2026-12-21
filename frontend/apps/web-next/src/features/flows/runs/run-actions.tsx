import { useAnnounce } from "@astryxdesign/core/hooks";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "@/lib/navigation";
import { useTranslations } from "use-intl";
import { useRef, useState } from "react";
import { ConfirmDialogControlled } from "@/components/composites/confirm-dialog";
import { EneoApiError } from "@/lib/api/errors";
import { RunActionButton } from "./run-action-button";
import { refusalText } from "./run-messages";
import { runStepViews, type RunStepView } from "./run-progress";
import { runHref } from "./run-routes";
import { startedByUser } from "./run-starter";
import { isCancellable, runStatusView } from "./run-status";
import {
  cancelRun,
  newIdempotencyKey,
  retryRun,
  runKeys,
  type RunDetail,
  type RunError,
  type RunGraph,
  type RunRetry,
  type RunStep,
  type RunSummary
} from "./runs-api";

/**
 * Retry from the failed step and cancel, wherever a run is shown (its page,
 * a row of the runs list): the same rules for when each is offered, the same
 * requests and confirmation, and the same words for what came of it. Each
 * place decides only where those words show (a notice, a toast).
 */

/** What came of an action, for the place that shows it. */
export type RunActionNotice = {
  status: "error" | "warning" | "info" | "success";
  title: string;
  description?: string;
  /** A page the notice points to, offered as a link beside it. */
  link?: { label: string; href: string };
  /** The failure an error notice reports, for a toast's support references (`toastApiError`). */
  error?: unknown;
};

/** Why an ended run cannot be run again (retried, or started anew) by this person now. */
export type RunHeldBack = "unpublished" | "version_changed" | "starter_only";

const EMPTY_EXTRACTION = "typed_io_empty_extraction";

/** Use only current reads. An extraction failure needs both to identify a missing document. */
export function runRetryFacts(
  graph: RunGraph,
  detail: Pick<RunDetail, "error"> | undefined,
  steps: readonly RunStepView[] | undefined
) {
  if (detail && steps) return { steps, error: detail.error };
  if (!steps) {
    const error = detail?.error;
    if (!error?.code || error.code === EMPTY_EXTRACTION) return null;
    const statuses = runStepViews(graph, null);
    return statuses.find((step) => step.order === 1)?.status ? { steps: statuses, error } : null;
  }

  // Later steps can inherit the same failure without running. Check the first
  // step after the completed prefix, where the server would resume.
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  for (const [index, { order, result }] of steps.entries()) {
    if (!result || order !== index + 1) return null;
    const node = nodes.get(result.step_id);
    if (node?.step_order !== order || node.run_status !== result.status) return null;
    if (result.status === "completed") continue;
    if (
      index === 0 ||
      result.status !== "failed" ||
      !result.started_at ||
      !result.error_code ||
      result.error_code === EMPTY_EXTRACTION ||
      result.document_text_missing
    )
      return null;
    return { steps };
  }
  return null;
}

/**
 * Which actions a run offers the person. Retry needs the right to run
 * flows, a failed run of the version published now whose first step
 * completed (the core reuses only a completed prefix; `facts` is null where
 * the steps are not known, as in the runs list) and, when the core names
 * the starter, the person who started it. A failed or cancelled run of a
 * published flow can be started anew. `primary` is the one to lead with.
 * The error's `retryable` does not demote it: the core sets it only for
 * the few codes after which a new run repeats no provider work, so false
 * says nothing about whether the same error comes back (a 503, a timeout).
 * A confirmed document text failure is different: retry reuses the same
 * files. Only a new run lets the starter replace them.
 */
export function runActions(
  run: Pick<RunSummary, "status" | "flow_version" | "started_by">,
  person: { canRun: boolean; userId: string; publishedVersion: number | null | undefined },
  facts: {
    steps: readonly { order: number; status: string | null; result?: RunStep | null }[];
    error?: RunError | null;
  } | null
): {
  retry: boolean;
  newRun: boolean;
  documentTextMissing: boolean;
  heldBack: RunHeldBack | null;
  primary: "retry" | "new_run" | null;
  cancel: boolean;
} {
  const failed = run.status === "failed";
  const ended = person.canRun && (failed || run.status === "cancelled");
  const reusable = facts?.steps.find((step) => step.order === 1)?.status === "completed";
  const heldBack: RunHeldBack | null = !ended
    ? null
    : person.publishedVersion == null
      ? "unpublished"
      : !failed
        ? null
        : run.flow_version !== person.publishedVersion
          ? "version_changed"
          : reusable && startedByUser(run, person.userId) === false
            ? "starter_only"
            : null;
  const error = facts?.error;
  const failedStep = facts?.steps.find((step) => step.order === error?.step_order);
  const documentTextMissing =
    failed &&
    error?.code === EMPTY_EXTRACTION &&
    failedStep?.status === "failed" &&
    failedStep.result?.status === "failed" &&
    failedStep.result.error_code === error.code &&
    (error.step_id == null || error.step_id === failedStep.result.step_id) &&
    failedStep.result.document_text_missing === true;
  const retry = person.canRun && failed && reusable && heldBack === null && !documentTextMissing;
  const newRun = ended && heldBack !== "unpublished";
  return {
    retry,
    newRun,
    documentTextMissing,
    heldBack,
    primary: retry ? "retry" : newRun ? "new_run" : null,
    cancel: isCancellable(run.status)
  };
}

/**
 * Retries a failed run from its failed step and opens the new run's page.
 * One key per retry of the run, so a lost response replays the same new run.
 * When the core answers with a retry started earlier (nothing new started),
 * the person is told so, with a link to that run, instead of being taken
 * there unawares.
 */
export function useRetryRun(
  run: { spaceRouteId: string; flowId: string; runId: string },
  report: (notice: RunActionNotice) => void
) {
  const { spaceRouteId, flowId, runId } = run;
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const router = useRouter();
  const retryKey = useRef<string | null>(null);
  return useMutation({
    mutationFn: () => {
      retryKey.current ??= newIdempotencyKey();
      return retryRun(flowId, runId, retryKey.current);
    },
    onSuccess: (child: RunRetry) => {
      void queryClient.invalidateQueries({ queryKey: runKeys.list(flowId) });
      const href = runHref(spaceRouteId, flowId, child.run.id);
      if (!child.created) {
        report({
          status: "info",
          title: t("flow_runs_retry_replayed"),
          link: { label: t("flow_runs_retry_replayed_open"), href }
        });
        return;
      }
      announce(t("flow_runs_retry_started", { order: child.first_executed_step_order }));
      router.push(href);
    },
    onError: (error) => {
      if (error instanceof EneoApiError && error.reason === "flow_run_idempotency_conflict") {
        retryKey.current = null;
      }
      report({
        status: "error",
        title: t("flow_runs_retry_failed"),
        description: refusalText(error, t),
        error
      });
    }
  });
}

/** "Kör om från steget som misslyckades", for a run `runActions` offers it for. */
export function RetryRunButton({
  spaceRouteId,
  flowId,
  runId,
  report,
  size,
  variant
}: {
  spaceRouteId: string;
  flowId: string;
  runId: string;
  report: (notice: RunActionNotice) => void;
  size?: "sm" | "md";
  variant?: "primary" | "secondary";
}) {
  const t = useTranslations();
  const retry = useRetryRun({ spaceRouteId, flowId, runId }, report);
  return (
    <RunActionButton
      label={t("flow_runs_retry")}
      size={size}
      variant={variant}
      onClick={() => {
        if (!retry.isPending) retry.mutate();
      }}
      isLoading={retry.isPending}
      isInterruptible
    />
  );
}

/**
 * Cancels a run after a confirmation that says what cancelling cannot undo.
 * A run that had already ended comes back unchanged, and the person hears so.
 */
export function CancelRunButton({
  flowId,
  runId,
  report,
  onCancelled,
  size,
  variant = "destructive"
}: {
  flowId: string;
  runId: string;
  report: (notice: RunActionNotice) => void;
  /**
   * The run is cancelled and read again, so this button and its dialog go:
   * the place that shows the run moves focus on (`useFocusRescue`).
   */
  onCancelled: () => void;
  size?: "sm" | "md";
  /** Ghost where cancelling sits beside the action the run is waiting for. */
  variant?: "destructive" | "ghost";
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const cancel = useMutation({
    mutationFn: () => cancelRun(flowId, runId),
    onSuccess: async (run) => {
      const reread = Promise.all([
        queryClient.invalidateQueries({ queryKey: runKeys.run(flowId, runId) }),
        queryClient.invalidateQueries({ queryKey: runKeys.list(flowId) })
      ]);
      if (run.status === "cancelled") {
        announce(t("flow_runs_cancel_done"));
        // The dialog stays open until the run reads as cancelled and this
        // button goes with it: closing it first would return focus to a
        // button about to go.
        await reread;
        onCancelled();
        return;
      }
      setConfirming(false);
      report({
        status: "info",
        title: t("flow_runs_cancel_already_ended", {
          status: t(runStatusView(run.status).labelKey)
        })
      });
    },
    onError: (error) => {
      setConfirming(false);
      report({
        status: "error",
        title: t("flow_runs_cancel_failed"),
        description: refusalText(error, t),
        error
      });
    }
  });
  return (
    <>
      <RunActionButton
        label={t("flow_runs_cancel")}
        variant={variant}
        size={size}
        onClick={() => setConfirming(true)}
        isLoading={cancel.isPending}
        isInterruptible
      />
      <ConfirmDialogControlled
        open={confirming}
        onOpenChange={(open) => {
          if (!cancel.isPending) setConfirming(open);
        }}
        title={t("flow_runs_cancel_title")}
        description={t("flow_runs_cancel_description")}
        confirmLabel={t("flow_runs_cancel_confirm")}
        cancelLabel={t("flow_runs_cancel_keep")}
        pending={cancel.isPending}
        onConfirm={() => cancel.mutate()}
      />
    </>
  );
}
