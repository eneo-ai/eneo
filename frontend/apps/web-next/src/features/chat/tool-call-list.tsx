import { Button } from "@astryxdesign/core/Button";
import { Collapsible, CollapsibleGroup } from "@/components/astryx/collapsible";
import { Item } from "@astryxdesign/core/Item";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Ban, CircleCheck, CircleX, Clock, Copy, LoaderCircle, Square, Wrench } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useLocale, useTranslations } from "use-intl";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import { retryTransientFailure } from "@/lib/api/query";
import { cn } from "@/lib/utils";
import { ACTIVITY_STATUS_KEY, type StepStatus, type ToolCall, type ToolPart } from "./activity";
import { callTimingKey, type TurnDurations } from "./activity-timings";
import { formatSeconds } from "./format";
import {
  fileIdFromUrl,
  suggestionRunsLabel,
  toolPresentation,
  toolTarget,
  type AttachedFile
} from "./tool-presentation";
import { useCopy } from "@/lib/hooks/use-copy";

/**
 * The calls of one tool step in the Steg tab: a row per call (what it did,
 * what it did it to, how long it took) that opens to the arguments and the
 * result. The server is named once above the rows when the calls share it.
 */

const CALL_ICON: Record<StepStatus, { icon: LucideIcon; className: string; spin?: boolean }> = {
  done: { icon: CircleCheck, className: "text-ax-success" },
  running: { icon: LoaderCircle, className: "text-ax-text-accent", spin: true },
  waiting: { icon: Clock, className: "text-ax-text-secondary" },
  error: { icon: CircleX, className: "text-ax-error" },
  denied: { icon: Ban, className: "text-ax-warning" },
  "previous-attempt": { icon: Clock, className: "text-ax-text-secondary" },
  deferred: { icon: Clock, className: "text-ax-text-secondary" },
  stopped: { icon: Square, className: "text-ax-text-secondary" }
};

function CallStatusIcon({ status, label }: { status: StepStatus; label?: string }) {
  const { icon: Icon, className, spin } = CALL_ICON[status];
  return (
    <span className="flex size-4 items-center justify-center">
      <Icon
        aria-hidden="true"
        className={cn("size-3.5", className, spin && "animate-spin")}
        strokeWidth={2.2}
      />
      {label && <span className="sr-only">{label}</span>}
    </span>
  );
}

// Both the stream and saved calls can carry a status code instead of an explanation.
function callError(part: ToolPart, t: ReturnType<typeof useTranslations>) {
  if (part.state !== "output-error") return undefined;
  if (part.errorText === "denied") return t("chat_step_status_denied");
  if (part.errorText === "timeout_denied") return t("chat_tool_approval_timed_out");
  if (!part.errorText || part.errorText === "failed") return t("chat_step_status_error");
  return part.errorText;
}

function callArguments(part: ToolPart): Record<string, unknown> {
  return part.input && typeof part.input === "object" && !Array.isArray(part.input)
    ? (part.input as Record<string, unknown>)
    : {};
}

/**
 * The arguments as a label/value list. A read of an attachment shows the
 * file's name and the position instead of its signed url; anything else
 * shows each argument, objects as JSON.
 */
function CallArguments({ part, files }: { part: ToolPart; files: AttachedFile[] }) {
  const t = useTranslations();
  const locale = useLocale();
  const args = callArguments(part);
  const entries = Object.entries(args);
  if (entries.length === 0) return null;

  const fileId = fileIdFromUrl(args.url);
  const file = fileId ? files.find((item) => item.id === fileId) : undefined;
  const rows = entries.map(([key, value]) => {
    if (key === "include_runs" && typeof value === "boolean") {
      const label = suggestionRunsLabel(part, t);
      if (label) return { key, label, value: t(value ? "yes" : "no") };
    }
    if (key === "url" && file) {
      return { key, label: t("chat_tool_argument_file"), value: file.name };
    }
    if (key === "offset" && file && typeof value === "number") {
      return {
        key,
        label: t("from"),
        value:
          value > 0 ? new Intl.NumberFormat(locale).format(value) : t("chat_tool_argument_start")
      };
    }
    return {
      key,
      label: key,
      value: typeof value === "string" ? value : JSON.stringify(value, null, 2)
    };
  });

  return (
    <div className="flex flex-col gap-1">
      <p className="text-ax-text-secondary text-[11px] font-semibold">{t("chat_tool_arguments")}</p>
      {/* The panel's small type: the list's own labels are sized for a page. */}
      <div className="text-[12px] [&_.astryx-metadata-list-item]:text-[12px] [&_.astryx-metadata-list-item_*]:text-[12px]">
        <MetadataList label={{ position: "top" }}>
          {rows.map((row) => (
            <MetadataListItem key={row.key} label={row.label}>
              <span className="text-[12px] break-words whitespace-pre-wrap">{row.value}</span>
            </MetadataListItem>
          ))}
        </MetadataList>
      </div>
    </div>
  );
}

/**
 * How often a result not found is asked for again: the answer's save, which
 * holds its calls' results, can reach the server just after the answer's end
 * (a stopped answer is saved after the stream closes).
 */
const NOT_STORED_YET_TRIES = 3;

/**
 * The result, loaded when the row is open, in a scroll box with a copy button.
 * The server keeps a call's result with the answer, saved when the answer
 * ends: while it is written, the row says the result comes then.
 */
function CallResult({
  part,
  sessionId,
  shown,
  stored
}: {
  part: ToolPart;
  sessionId: string | null;
  shown: boolean;
  stored: boolean;
}) {
  const t = useTranslations();
  const locale = useLocale();
  const { copy } = useCopy();
  const finished = part.state === "output-available" || part.state === "output-error";
  const loadable = Boolean(sessionId && part.toolCallId && finished);
  const canLoad = loadable && shown && stored;
  const result = useQuery({
    queryKey: ["conversations", "tool-call-result", sessionId, part.toolCallId],
    enabled: canLoad,
    staleTime: Infinity,
    retry: (failures, error) =>
      error instanceof EneoApiError && error.status === 404
        ? failures < NOT_STORED_YET_TRIES
        : retryTransientFailure(failures, error),
    queryFn: async () => {
      const response = await unwrap(
        browserApi.GET("/api/v1/conversations/{session_id}/tool-calls/{tool_call_id}/result/", {
          params: { path: { session_id: sessionId!, tool_call_id: part.toolCallId } }
        })
      );
      return response.result ?? null;
    }
  });
  const errorText = callError(part, t);
  if (loadable && !stored && !errorText) {
    return (
      <p className="text-ax-text-secondary text-[12.5px]">{t("chat_tool_result_after_answer")}</p>
    );
  }
  if (!canLoad) {
    return errorText ? <p className="text-ax-error text-[12.5px]">{errorText}</p> : null;
  }
  const text =
    typeof result.data === "string" && result.data.trim() ? result.data : (errorText ?? null);
  const body = result.isPending
    ? t("loading_ellipsis")
    : result.isError
      ? t("mcp_tool_response_load_error")
      : (text ?? t("mcp_tool_response_empty"));

  return (
    <div className="flex flex-col gap-1">
      <div className="flex min-h-6 items-center justify-between gap-2">
        <p className="text-ax-text-secondary text-[11px] font-semibold">{t("chat_tool_result")}</p>
        {text && (
          <Button
            label={t("copy")}
            isIconOnly
            variant="ghost"
            size="sm"
            icon={<Copy aria-hidden="true" className="size-3.5" />}
            onClick={() => void copy(text)}
          />
        )}
      </div>
      <ScrollableArea
        axis="block"
        label={t("chat_tool_result")}
        className="border-ax-border bg-ax-card rounded-ax-inner focus-visible:outline-ring max-h-40 border px-2.5 py-2 focus-visible:outline-2 focus-visible:-outline-offset-2"
      >
        <pre className="font-mono text-[11.5px] break-words whitespace-pre-wrap">{body}</pre>
      </ScrollableArea>
      {text && (
        <p className="text-ax-text-secondary text-[11.5px]">
          {t("chat_tool_result_length", {
            count: new Intl.NumberFormat(locale).format(text.length)
          })}
        </p>
      )}
    </div>
  );
}

export function ToolCallList({
  calls,
  files,
  sessionId,
  durations,
  stored
}: {
  calls: ToolCall[];
  files: AttachedFile[];
  sessionId: string | null;
  durations: TurnDurations | null;
  /** Whether the answer, which holds its calls' results, is saved: false while it is written. */
  stored: boolean;
}) {
  const t = useTranslations();
  // The rows open: a result is asked for when its row opens, never for a closed
  // row (the group keeps a closed row's content in the page).
  const [open, setOpen] = useState<string[]>([]);
  const locale = useLocale();
  const presented = calls.map((call) => ({
    call,
    presentation: toolPresentation(call.part, t, call.status === "done", call.approval),
    target: toolTarget(call.part, t, { files, locale })
  }));
  const servers = new Set(presented.map((item) => item.presentation.server));
  const sharedServer = servers.size === 1 ? (presented[0]?.presentation.server ?? null) : null;
  const serverLine = sharedServer ?? null;

  // The rows, with the label span fixes (its first child; the chevron is a
  // span too): it has no min-width, so a long description would push the
  // chevron out of the row instead of truncating.
  const rows = (
    <div className="px-1 [&_.astryx-collapsible-trigger]:min-h-9 pointer-coarse:[&_.astryx-collapsible-trigger]:min-h-11 [&_.astryx-collapsible-trigger>span:first-child]:min-w-0 [&_.astryx-collapsible-trigger>span:first-child]:flex-1 [&_.astryx-collapsible-trigger>span:first-child>*]:w-full">
      <CollapsibleGroup
        type="multiple"
        hasDividers
        density="compact"
        value={open}
        onChange={(value) => setOpen(Array.isArray(value) ? value : [value])}
      >
        {presented.map(({ call, presentation, target }) => {
          const status = t(ACTIVITY_STATUS_KEY[call.status]);
          const problem =
            call.status === "error"
              ? (callError(call.part, t) ?? status)
              : call.status === "denied" || call.status === "stopped"
                ? status
                : null;
          const detail =
            call.approval === "pending"
              ? t("chat_tool_awaiting_approval")
              : call.status === "previous-attempt" || call.status === "deferred"
                ? status
                : (problem ?? target);
          const description = [sharedServer ? null : presentation.server, detail]
            .filter(Boolean)
            .join(" · ");
          const duration = durations?.stepMs[callTimingKey(call.part.toolCallId)];
          return (
            <Collapsible
              key={call.part.toolCallId}
              value={call.part.toolCallId}
              defaultIsOpen={false}
              trigger={
                <Item
                  as="span"
                  density="compact"
                  align="start"
                  startContent={
                    <CallStatusIcon
                      status={call.status}
                      label={detail === status ? undefined : status}
                    />
                  }
                  label={<span className="text-[13px]">{presentation.label}</span>}
                  description={
                    description ? (
                      <span className={cn("text-[12px]", problem && "text-ax-error")}>
                        {description}
                      </span>
                    ) : undefined
                  }
                  descriptionLines={1}
                  endContent={
                    duration !== undefined ? (
                      <span className="text-ax-text-secondary text-[11.5px] tabular-nums">
                        {formatSeconds(duration, locale)}
                      </span>
                    ) : undefined
                  }
                />
              }
            >
              <div className="flex flex-col gap-2.5 ps-6 pb-2">
                <CallArguments part={call.part} files={files} />
                {call.status === "deferred" ? (
                  <p className="text-ax-text-secondary text-sm">
                    {t("chat_tool_deferred_description")}
                  </p>
                ) : (
                  <CallResult
                    part={call.part}
                    sessionId={sessionId}
                    shown={open.includes(call.part.toolCallId)}
                    stored={stored}
                  />
                )}
              </div>
            </Collapsible>
          );
        })}
      </CollapsibleGroup>
    </div>
  );

  return (
    <div className="border-ax-border bg-ax-card rounded-ax-element flex flex-col overflow-hidden border">
      {calls.length > 1 ? (
        // Several calls: a grey group header that folds the rows away.
        <Collapsible
          defaultIsOpen
          className="[&>.astryx-collapsible-trigger]:bg-ax-muted [&>.astryx-collapsible-trigger]:text-ax-text-secondary [&>.astryx-collapsible-trigger[aria-expanded=true]]:border-ax-border [&>.astryx-collapsible-trigger]:min-h-8 [&>.astryx-collapsible-trigger]:px-2.5 [&>.astryx-collapsible-trigger]:text-[12px] [&>.astryx-collapsible-trigger]:font-medium [&>.astryx-collapsible-trigger[aria-expanded=true]]:border-b"
          trigger={
            <span className="flex items-center gap-2">
              <Wrench aria-hidden="true" className="size-3.5 shrink-0" />
              <span className="truncate">
                {[t("chat_activity_tool_calls", { count: calls.length }), serverLine]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </span>
          }
        >
          {rows}
        </Collapsible>
      ) : (
        <>
          {serverLine && (
            <p className="text-ax-text-secondary border-ax-border bg-ax-muted border-b px-2.5 py-1.5 text-[12px] font-medium">
              {serverLine}
            </p>
          )}
          {rows}
        </>
      )}
    </div>
  );
}
