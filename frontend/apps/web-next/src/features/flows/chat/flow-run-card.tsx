import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { useAnnounce, useClipboard } from "@astryxdesign/core/hooks";
import { Check, CircleAlert, Copy, Play } from "lucide-react";
import { useTranslations } from "use-intl";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { IconTile } from "@/components/composites/icon-tile";
import { RefreshError } from "@/components/composites/query-state";
import { StatusLabel } from "@/components/composites/status-label";
import { useAppContext } from "@/components/providers/app-context";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, isFinalError } from "@/lib/api/errors";
import { pollEvery } from "@/lib/api/query";
import { toastApiError } from "@/lib/api/toast";
import { isFocusLost } from "@/lib/focus-rescue";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { ToolCallRecord } from "@/features/chat/side-panel/message-tool-calls";
import { isFlowsToolCall } from "./flows-tool-call";
import { CancelRunButton, runActions } from "../runs/run-actions";
import type { FlowPublic } from "../editor/step-types";
import { RunFailure } from "../runs/run-failure";
import { formatSeconds } from "../runs/run-format";
import { RunLiveProgress } from "../runs/run-live-progress";
import { progressSignature, runStepViews, tokenTotal } from "../runs/run-progress";
import { runHref } from "../runs/run-routes";
import {
  createPollClock,
  isCancellable,
  isTerminal,
  runDurationMs,
  runStatusView,
  shouldPoll,
  stepStatusView
} from "../runs/run-status";
import { stepTitle } from "../runs/run-steps";
import { RunText } from "../runs/run-text";
import { runProgressQueryOptions, type RunProgress } from "../runs/run-progress-read";
import { runDetailQueryOptions, runKeys, type RunDetail } from "../runs/runs-api";
import { useRunRead, useRunRefusal, useShownRead } from "../runs/use-shown-read";

/** The tools of the flow chat that start a run: a new one, or a failed one again. */
const RUN_STARTING_TOOLS = new Set(["run_flow", "retry_run"]);

/** The run a `run_flow` or `retry_run` call of the flow chat started, from the call's data; null for any other call. */
export function startedRunId(
  call: Pick<ToolCallRecord, "toolName" | "structuredContent" | "serverName" | "isInternal">
): string | null {
  if (!isFlowsToolCall(call) || !RUN_STARTING_TOOLS.has(call.toolName)) return null;
  const runId = call.structuredContent?.run_id;
  return typeof runId === "string" && runId ? runId : null;
}

type CardFlow = Pick<FlowPublic, "id" | "name" | "permissions" | "published_version">;

/** The chat's card for a tool call: the run card for a run the chat started, nothing for other calls. */
export function flowRunCardFor(
  call: ToolCallRecord,
  flow: CardFlow,
  spaceRouteId: string,
  onAskChat?: (text: string) => void
): ReactNode {
  const runId = startedRunId(call);
  if (!runId) return null;
  return (
    <FlowRunCard flow={flow} runId={runId} spaceRouteId={spaceRouteId} onAskChat={onAskChat} />
  );
}

/** The result of a completed run as text, when it has one; null for files and structured values. */
function resultText(run: RunDetail | undefined): string | null {
  const result = run?.result;
  if (!result) return null;
  if (result.kind === "inline_text") return result.text;
  if (result.kind === "file_backed_text") return result.preview;
  return null;
}

/**
 * A run the flow chat started, drawn in the answer where it was started:
 * what it is doing step by step while it runs (read the way the run page
 * reads it, so the model does not have to wait for it), the result when it
 * is done, why it failed when it did, and the way to the run's own page.
 * Reopening the conversation shows the run as it ended. Once the run has
 * ended, "Förklara felet", "Förbättra utifrån körningen" and "Resultatet
 * blev fel" put a prepared request about this run in the composer
 * (`onAskChat`), never send it; while it waits for review, "Rätta
 * resultatet" asks the chat to propose the correction in the review, the
 * one place a run's content can still change.
 */
export function FlowRunCard({
  flow,
  runId,
  spaceRouteId,
  onAskChat
}: {
  flow: CardFlow;
  runId: string;
  spaceRouteId: string;
  onAskChat?: (text: string) => void;
}) {
  const t = useTranslations();
  const { can, user } = useAppContext();
  const { id: flowId, name: flowName } = flow;
  const announce = useAnnounce();
  const { copy } = useClipboard({ announce: t("copied_to_clipboard") });
  const [clock] = useState(() => createPollClock());
  const lastStatus = useRef<string | null>(null);
  const cardFocused = useRef(false);
  const unavailableCard = useRef<HTMLElement>(null);

  // The content-free status and graph, polled while the run moves (the
  // run page's own read, so the two never read twice). A finished run's
  // result, sent after it, is followed on its page, not here.
  const progress = useRunRead({
    ...runProgressQueryOptions(flowId, runId),
    refetchInterval: pollEvery<RunProgress>((data) =>
      data
        ? clock(progressSignature(data.status, data.graph), shouldPoll(data.status.status))
        : false
    ),
    refetchIntervalInBackground: false
  });
  const summary = progress.data?.status;
  const status = summary?.status ?? null;
  const settled = status ? isTerminal(status) : false;
  const signature = progress.data
    ? progressSignature(progress.data.status, progress.data.graph)
    : null;
  // The audited detail (the result, the error, what it used): read once the
  // run has ended, and again only if it moved; a failed read again keeps it.
  const detail = useShownRead(
    useRunRead({
      ...runDetailQueryOptions(browserApi, flowId, runId, signature ?? ""),
      enabled: signature !== null && settled
    })
  );
  // Only the run page reads the steps. Its refusal also covers this cached result.
  const stepsRefusal = useRunRefusal(runKeys.steps(flowId, runId, signature ?? ""));
  const unavailable =
    [progress, detail].find((read) => isFinalError(read.error))?.error ?? stepsRefusal;
  const steps = progress.data ? runStepViews(progress.data.graph, null) : [];
  // A transient error alone does not make a retry possible. Use the same
  // version, starter and completed-prefix checks as the run page.
  const canRetry =
    summary &&
    detail.data?.error?.retryable &&
    !detail.data.error.details?.tool_call_possible &&
    runActions(
      summary,
      {
        canRun: can("flows_run") && flow.permissions.can_run,
        userId: user.id,
        publishedVersion: flow.published_version
      },
      { steps }
    ).retry;

  useEffect(() => {
    if (unavailable) {
      if (cardFocused.current && isFocusLost()) unavailableCard.current?.focus();
      cardFocused.current = false;
      lastStatus.current = null;
      return;
    }
    if (status && lastStatus.current && lastStatus.current !== status) {
      announce(t("flow_runs_status_now", { status: t(runStatusView(status).labelKey) }));
    }
    lastStatus.current = status;
  }, [announce, status, t, unavailable]);

  const href = runHref(spaceRouteId, flowId, runId);
  const label = t("flows_run_card_title", { flow: flowName });
  if (unavailable instanceof EneoApiError) {
    const denied = unavailable.status === 401 || unavailable.status === 403;
    return (
      <section aria-label={label} ref={unavailableCard} tabIndex={-1}>
        <Banner
          role="alert"
          status="error"
          title={denied ? t("permission_denied") : t("flow_run_gone_title")}
          description={
            denied ? t("flow_error_flow_run_access_denied") : t("flow_run_gone_description")
          }
        />
      </section>
    );
  }
  const view = status ? runStatusView(status) : null;
  const text = status === "completed" ? resultText(detail.data) : null;
  const tokens = tokenTotal(
    detail.data?.token_usage?.num_tokens_input,
    detail.data?.token_usage?.num_tokens_output
  );
  const duration = summary ? runDurationMs(summary) : null;
  const facts = [
    summary ? t("flow_runs_version", { version: summary.flow_version }) : null,
    steps.length > 0 && settled ? t("flows_run_card_steps", { count: steps.length }) : null,
    duration !== null ? formatSeconds(duration / 1000, t) : null,
    tokens !== null ? t("flow_runs_tokens", { count: tokens }) : null
  ].filter((fact): fact is string => fact !== null);

  return (
    <section
      aria-label={label}
      onFocusCapture={() => {
        cardFocused.current = true;
      }}
      onBlurCapture={() => {
        cardFocused.current = false;
      }}
      className="border-ax-border bg-ax-sunken rounded-ax-container flex w-full flex-col gap-3 border p-3.5 font-sans"
    >
      <div className="flex items-center gap-2.5">
        <IconTile
          size="sm"
          hue={status === "completed" ? "teal" : status === "failed" ? "pink" : "blue"}
          icon={
            status === "completed" ? (
              <Check className="size-4" />
            ) : status === "failed" ? (
              <CircleAlert className="size-4" />
            ) : (
              <Play className="size-4" />
            )
          }
        />
        <div className="flex min-w-0 flex-1 flex-col">
          <h3 className="m-0 text-[13.5px] font-semibold">{label}</h3>
          {facts.length > 0 ? (
            <p className="text-ax-text-secondary m-0 text-xs">{facts.join(" · ")}</p>
          ) : null}
        </div>
        {view ? (
          <StatusLabel
            status={view.tone}
            label={t(view.labelKey)}
            isPulsing={view.isPulsing}
            className="text-ax-text text-[13px] font-semibold"
          />
        ) : null}
      </div>

      {progress.isError ? (
        <p className="text-ax-error m-0 text-sm">{t("flows_run_card_unavailable")}</p>
      ) : null}
      <RefreshError queries={[detail]} />

      {summary && !settled ? (
        <>
          <RunLiveProgress summary={summary} steps={steps} />
          {steps.length > 0 ? (
            <ol className="m-0 flex list-none flex-col gap-1 p-0">
              {steps.map((step) => {
                const stepView = stepStatusView(step.status);
                return (
                  <li key={step.order} className="flex items-center gap-2 text-sm">
                    <StatusLabel
                      status={stepView.tone}
                      label={stepTitle(step, t)}
                      isPulsing={stepView.isPulsing}
                      className={cn("text-ax-text", step.status === "running" && "font-semibold")}
                    />
                    <span className="flex-1" />
                    <span className="text-ax-text-secondary text-xs">{t(stepView.labelKey)}</span>
                  </li>
                );
              })}
            </ol>
          ) : null}
        </>
      ) : null}

      {status === "completed" && detail.data ? (
        text ? (
          <div className="flex flex-col gap-1.5">
            <p className="text-ax-text-secondary m-0 text-xs font-semibold">
              {t("flows_run_card_result")}
            </p>
            <div className="border-ax-border bg-ax-surface rounded-ax-element line-clamp-[8] border px-3 py-2">
              <RunText text={text} />
            </div>
          </div>
        ) : (
          <p className="text-ax-text-secondary m-0 text-sm">
            {t("flows_run_card_result_elsewhere")}
          </p>
        )
      ) : null}

      {status === "failed" && detail.data?.error ? (
        <RunFailure
          error={detail.data.error}
          rerunOffered={Boolean(canRetry && onAskChat)}
          stepName={(order) => steps.find((step) => step.order === order)?.label ?? null}
        />
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <Button
          href={href}
          size="sm"
          label={settled ? t("flows_run_card_show_run") : t("flows_run_card_open_run")}
        />
        {text ? (
          <Button
            size="sm"
            variant="ghost"
            label={t("copy")}
            icon={<Copy aria-hidden="true" className="size-4" />}
            onClick={() => void copy(text)}
          />
        ) : null}
        {onAskChat && canRetry ? (
          <Button
            size="sm"
            variant="ghost"
            label={t("flows_run_card_retry")}
            onClick={() => onAskChat(t("flows_run_card_retry_request", { run: runId }))}
          />
        ) : null}
        {onAskChat && status === "failed" ? (
          <Button
            size="sm"
            variant="ghost"
            label={t("flows_run_card_explain")}
            onClick={() => onAskChat(t("flows_run_card_explain_request", { run: runId }))}
          />
        ) : null}
        {onAskChat && (status === "completed" || status === "failed") ? (
          <Button
            size="sm"
            variant="ghost"
            label={t("flows_run_card_improve")}
            onClick={() => onAskChat(t("flows_run_card_improve_request", { run: runId }))}
          />
        ) : null}
        {onAskChat && status === "completed" ? (
          <Button
            size="sm"
            variant="ghost"
            label={t("flows_run_card_wrong")}
            onClick={() => onAskChat(t("flows_run_card_wrong_request", { run: runId }))}
          />
        ) : null}
        {onAskChat && status === "awaiting_review" ? (
          <Button
            size="sm"
            variant="ghost"
            label={t("flows_run_card_correct")}
            onClick={() => onAskChat(t("flows_run_card_correct_request", { run: runId }))}
          />
        ) : null}
        {status && isCancellable(status) ? (
          <CancelRunButton
            flowId={flowId}
            runId={runId}
            size="sm"
            report={(notice) =>
              notice.status === "error"
                ? toastApiError(notice.error, t, {
                    title: notice.title,
                    message: notice.description
                  })
                : toast.info(notice.title, { description: notice.description })
            }
            onCancelled={() => undefined}
          />
        ) : null}
      </div>
    </section>
  );
}
