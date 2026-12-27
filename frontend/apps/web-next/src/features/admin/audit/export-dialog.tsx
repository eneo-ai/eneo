import { useAnnounce } from "@astryxdesign/core/hooks";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useTranslations } from "use-intl";
import { useEffect, useRef, useState } from "react";
import { ListError } from "@/components/composites/query-state";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from "@/components/ui/select";
import { API_BASE } from "@/lib/api/base";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import { pollWhile } from "@/lib/api/query";
import { toastApiError } from "@/lib/api/toast";
import { useFocusRescue } from "@/lib/focus-rescue";
import { saveUrl } from "@/features/files/signed-file-url";
import {
  AUDIT_LOGS_KEY,
  auditExportRequest,
  MIN_LOG_SEARCH_LENGTH,
  type ExportJobRequest,
  type AuditExportFormat,
  type AuditFilters
} from "./audit";

const POLL_MS = 2000;
const RUNNING = new Set(["pending", "processing"]);
const hasAccessEnded = (error: unknown) => error instanceof EneoApiError && error.status === 401;
/** The server's answers to a cancellation of an export that is over, or gone. */
const isOver = (error: unknown) =>
  error instanceof EneoApiError && (error.status === 400 || error.status === 404);

const cancelExport = (job_id: string) =>
  unwrap(
    browserApi.POST("/api/v1/audit/logs/export/{job_id}/cancel", { params: { path: { job_id } } })
  );

/**
 * Refresh the authorized status before each download, then let the browser
 * stream its signed file. Large exports never need a browser-sized blob.
 */
export function ExportDialog({
  open,
  onOpenChange,
  filters,
  isListLoading = false
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** A failed list has no filters that can be exported. */
  filters: AuditFilters | null;
  /** The list still shows other filters than these: a new export waits for it. */
  isListLoading?: boolean;
}) {
  const t = useTranslations();
  const queryClient = useQueryClient();
  const [jobId, setJobId] = useState<string | null>(null);
  const [format, setFormat] = useState<AuditExportFormat>("csv");

  // Once the access session has ended, the list finds out too, and the page asks
  // for a new reason. Also from an export that is let go: the log is still open
  // behind the dialog.
  function tellList(error: unknown) {
    if (hasAccessEnded(error)) void queryClient.invalidateQueries({ queryKey: AUDIT_LOGS_KEY });
  }
  function tellUser(error: unknown) {
    if (!hasAccessEnded(error)) toastApiError(error, t);
  }
  function onRefusal(error: unknown) {
    tellList(error);
    tellUser(error);
  }

  /** Nobody can get the file of an export that the dialog lets go, so it is not made either. */
  function cancelUnseen(job_id: string) {
    cancelExport(job_id).catch(tellList); // Refused, the export ends by itself.
  }

  const request = filters && auditExportRequest(filters, format);
  const latestStart = useRef({ isLetGo: false });
  const start = useMutation({
    mutationFn: (body: ExportJobRequest) =>
      unwrap(browserApi.POST("/api/v1/audit/logs/export/async", { body })),
    onMutate: () => (latestStart.current = { isLetGo: false }),
    onSuccess: ({ job_id }, _body, { isLetGo }) => {
      if (isLetGo) cancelUnseen(job_id);
    },
    onError: tellList
  });

  const {
    data: status,
    error: statusError,
    isError: statusIsError,
    isFetching: statusIsFetching,
    refetch: refetchStatus
  } = useQuery({
    queryKey: ["audit-export", jobId],
    enabled: open && jobId !== null,
    refetchInterval: pollWhile((job) => RUNNING.has(job?.status ?? ""), POLL_MS),
    queryFn: () =>
      unwrap(
        browserApi.GET("/api/v1/audit/logs/export/{job_id}/status", {
          params: { path: { job_id: jobId as string } }
        })
      )
  });

  // The access session can also end while a long export runs.
  const endedWhileRunning = hasAccessEnded(statusError);
  useEffect(() => {
    if (endedWhileRunning) void queryClient.invalidateQueries({ queryKey: AUDIT_LOGS_KEY });
  }, [endedWhileRunning, queryClient]);

  const cancel = useMutation({
    mutationFn: cancelExport,
    onSettled: (_answer, error) => {
      if (error && !isOver(error)) onRefusal(error);
      else void queryClient.invalidateQueries({ queryKey: ["audit-export", jobId] });
    }
  });

  const download = useMutation({
    mutationFn: async () => {
      const latest = await unwrap(
        browserApi.GET("/api/v1/audit/logs/export/{job_id}/status", {
          params: { path: { job_id: jobId as string } }
        })
      );
      if (!latest.signed_download_url)
        throw new EneoApiError("Export is no longer available", { status: 404 });
      const url = new URL(latest.signed_download_url, window.location.origin);
      if (
        url.pathname !==
          `/api/v1/audit/logs/export/${encodeURIComponent(jobId as string)}/signed-download` ||
        !url.searchParams.get("token")
      ) {
        throw new Error("Unexpected audit export URL");
      }
      return `${API_BASE}${url.pathname}${url.search}`;
    },
    onSuccess: (url) => saveUrl(url, ""),
    onError: onRefusal
  });

  const expired =
    statusIsError && statusError instanceof EneoApiError && statusError.status === 404;
  const running =
    !expired && (status ? RUNNING.has(status.status) : jobId !== null && !statusIsError);
  // The server accepts a cancellation at once, but the export ends only when a
  // worker gets to it.
  const cancelling =
    running && cancel.variables === jobId && (cancel.isPending || cancel.isSuccess);
  const complete = status?.status === "completed";
  const failed = status?.status === "failed";
  const cancelled = status?.status === "cancelled";
  const terminal = complete || failed || cancelled || statusIsError;
  const statusMessage = complete
    ? t("audit_export_completed")
    : cancelled
      ? t("audit_export_cancelled")
      : expired
        ? t("audit_export_expired")
        : statusIsError
          ? t("audit_export_status_error")
          : failed
            ? (status.error_message ?? t("audit_export_failed"))
            : cancelling
              ? t("audit_export_cancelling")
              : status
                ? t("audit_exporting")
                : t("audit_export_preparing");
  const announce = useAnnounce();
  useEffect(() => {
    // Each change of the export's state is announced once; polling that keeps
    // the same text says nothing.
    if (jobId) announce(statusMessage);
  }, [jobId, statusMessage, announce]);

  // A step takes its buttons with it when it ends. The title stays, and is where
  // the dialog puts focus when it opens.
  const step = jobId ? statusMessage : request ? "form" : "refused";
  const lastStep = useRef(step);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const rescueFocus = useFocusRescue();
  useEffect(() => {
    if (open && step !== lastStep.current) rescueFocus(() => titleRef.current);
    lastStep.current = step;
  }, [open, step, rescueFocus]);

  function dismiss() {
    if (jobId && running && !cancelling) cancelUnseen(jobId);
    setJobId(null);
    // An export still starting is let go too. It would otherwise be shown the
    // next time, when the list can have other filters.
    latestStart.current.isLetGo = true;
    start.reset();
    onOpenChange(false);
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && dismiss()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle ref={titleRef}>{t("export")}</DialogTitle>
          <DialogDescription>{t("audit_logs_description")}</DialogDescription>
        </DialogHeader>

        {jobId ? (
          <div className="flex flex-col gap-3">
            {statusIsError && !expired ? (
              <ListError
                error={statusError}
                title={t("audit_export_status_error")}
                isRetrying={statusIsFetching}
                onRetry={() => void refetchStatus()}
              />
            ) : (
              <>
                {!statusIsError && (
                  <Progress value={status?.progress ?? 0} aria-label={statusMessage} />
                )}
                <p className="text-muted-foreground text-sm">{statusMessage}</p>
              </>
            )}
          </div>
        ) : !request ? (
          <p role="alert">
            {filters
              ? t("audit_search_too_short", { min: MIN_LOG_SEARCH_LENGTH })
              : t("audit_error_loading")}
          </p>
        ) : (
          <div className="flex flex-col gap-3">
            <p className="text-muted-foreground text-sm">{t("audit_export_hint")}</p>
            <div className="flex flex-col gap-2">
              <Label htmlFor="audit-export-format">{t("audit_export_format")}</Label>
              <Select
                value={format}
                onValueChange={(value) => setFormat(value as AuditExportFormat)}
                disabled={start.isPending}
              >
                <SelectTrigger id="audit-export-format" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="csv">CSV</SelectItem>
                  <SelectItem value="json">JSON</SelectItem>
                  <SelectItem value="jsonl">JSONL</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
        )}

        <DialogFooter>
          {complete ? (
            <>
              <Button variant="outline" onClick={dismiss}>
                {t("close")}
              </Button>
              <Button aria-busy={download.isPending || undefined} onClick={() => download.mutate()}>
                <Download className="size-4" /> {t("download")}
              </Button>
            </>
          ) : running ? (
            // Busy, a button stays enabled so it keeps focus; a second press is ignored.
            <Button
              variant="destructive"
              aria-busy={cancelling || undefined}
              onClick={() => jobId && cancel.mutate(jobId)}
            >
              {t("cancel")}
            </Button>
          ) : terminal && jobId ? (
            <>
              <Button variant="outline" onClick={dismiss}>
                {t("close")}
              </Button>
              <Button onClick={() => setJobId(null)}>{t("try_again")}</Button>
            </>
          ) : !request ? (
            <Button onClick={dismiss}>{t("close")}</Button>
          ) : (
            <>
              <Button variant="outline" onClick={dismiss}>
                {t("cancel")}
              </Button>
              <Button
                aria-busy={start.isPending || isListLoading || undefined}
                // Here, so that a start that is let go is neither shown nor reported.
                onClick={() =>
                  start.mutate(request, {
                    onSuccess: (job) => setJobId(job.job_id),
                    onError: tellUser
                  })
                }
              >
                {t("export")}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
