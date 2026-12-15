import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@/components/astryx/dialog";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type CSSProperties, useId, useRef, useState } from "react";
import { useFormatter, useTranslations } from "use-intl";
import { TextInput } from "@/components/astryx/text-input";
import { RETENTION_MAX_DAYS } from "@/features/spaces/retention-days";
import { browserApi } from "@/lib/api/browser";
import { EneoApiError, unwrap } from "@/lib/api/errors";
import { toastApiError } from "@/lib/api/toast";
import { usePhoneScreen } from "@/lib/hooks/use-media-match";
import { toast } from "@/lib/toast";
import { flowKeys, type FlowPublic } from "./flows-api";

/** The backend's MAX_RETENTION_HOURS (backend/src/eneo/data_retention/constants.py). */
export const INPUT_FILE_RETENTION_MAX_HOURS = RETENTION_MAX_DAYS * 24;

/**
 * Parses the field for the uploaded files' time: empty keeps them as long as the run
 * (`null`), whole hours within 1-{@link INPUT_FILE_RETENTION_MAX_HOURS} are that number,
 * and anything else is invalid (`undefined`).
 */
export function parseRetentionHours(value: string): number | null | undefined {
  if (value === "") return null;
  if (!/^\d+$/.test(value)) return undefined;
  const hours = Number(value);
  return hours >= 1 && hours <= INPUT_FILE_RETENTION_MAX_HOURS ? hours : undefined;
}

/** The run's time in days from a 9086 refusal, or null for any other error. */
function refusedCapDays(error: unknown): number | null {
  if (!(error instanceof EneoApiError) || error.code !== 9086) return null;
  const days = error.context?.cap_days;
  return typeof days === "number" ? days : null;
}

/** The instant `hours` hours back: a file uploaded before it is due. */
function hoursAgo(hours: number) {
  return new Date(Date.now() - hours * 3_600_000);
}

/**
 * The flow's time for the files uploaded to its runs, or none to keep them as long as the
 * run. It has an endpoint of its own beside the run's time. Unlike the run's time it
 * removes on its own in every space, and it covers files that are already there: a time
 * that is set or shortened shows which uploads go and is saved only once the person has
 * ticked that they understand.
 */
export function FlowInputFileRetentionDialog({
  flow,
  open,
  onOpenChange
}: {
  flow: FlowPublic;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const t = useTranslations();
  const phone = usePhoneScreen();
  return (
    <Dialog
      isOpen={open}
      onOpenChange={onOpenChange}
      purpose="form"
      width={480}
      variant={phone ? "fullscreen" : "standard"}
      // Astryx finds the title when the dialog mounts, and a closed one renders nothing.
      aria-label={t("flows_retention_input_files_change")}
    >
      {open ? <InputFileRetentionForm flow={flow} onClose={() => onOpenChange(false)} /> : null}
    </Dialog>
  );
}

function InputFileRetentionForm({ flow, onClose }: { flow: FlowPublic; onClose: () => void }) {
  const t = useTranslations();
  const phone = usePhoneScreen();
  const format = useFormatter();
  const formId = useId();
  const warningId = useId();
  const unitId = useId();
  const queryClient = useQueryClient();
  const field = useRef<HTMLInputElement>(null);
  const acknowledge = useRef<HTMLInputElement>(null);
  const savedHours = flow.run_input_file_retention_hours ?? null;
  // Until the person edits it, the field shows the time as last read.
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? savedHours?.toString() ?? "";
  // Undefined is invalid.
  const hours = draft === null ? savedHours : parseRetentionHours(draft.trim());
  const [refused, setRefused] = useState(false);
  const [understood, setUnderstood] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState(false);
  // The run's time as the flow says it, or as a refusal named it since.
  const [refusedCap, setRefusedCap] = useState<number | null>(null);
  const capDays = refusedCap ?? flow.run_history_retention.effective_days ?? null;
  const capHours = capDays === null ? null : capDays * 24;

  const save = useMutation({
    mutationFn: (sent: number | null) =>
      unwrap(
        browserApi.PUT("/api/v1/settings/flow-run-retention-policy/flows/{flow_id}/input-files", {
          params: { path: { flow_id: flow.id } },
          body: { input_files: sent === null ? null : { hours: sent } }
        })
      ),
    onSuccess: async (saved) => {
      const key = flowKeys.flow(flow.id);
      // The answer is the server's as of the save; an older read in flight must not replace it.
      await queryClient.cancelQueries({ queryKey: key, exact: true });
      queryClient.setQueryData<FlowPublic>(key, (current) =>
        current
          ? { ...current, run_input_file_retention_hours: saved.input_files?.hours ?? null }
          : current
      );
      void queryClient.invalidateQueries({ queryKey: key, exact: true });
      toast.success(t("flows_retention_input_files_saved"));
      onClose();
    },
    onError: (error) => {
      const days = refusedCapDays(error);
      if (days === null) {
        toastApiError(error, t);
        return;
      }
      // The run's time is shorter than the flow as read said: the field names it.
      setRefusedCap(days);
      void queryClient.invalidateQueries({ queryKey: flowKeys.flow(flow.id), exact: true });
      field.current?.focus();
    }
  });

  const overCap = typeof hours === "number" && capHours !== null && hours > capHours;
  const problem =
    refused && hours === undefined
      ? t("flows_retention_days_range", { min: 1, max: INPUT_FILE_RETENTION_MAX_HOURS })
      : overCap && capDays !== null && capHours !== null
        ? t("flows_retention_input_files_over_cap", { hours: capHours, days: capDays })
        : undefined;
  const hint = problem
    ? undefined
    : capDays !== null && capHours !== null
      ? t("flows_retention_input_files_cap_hint", { hours: capHours, days: capDays })
      : t("flows_retention_input_files_empty");
  // A time that is set, or shorter than the one saved, removes files that are already there.
  const removes =
    draft !== null &&
    typeof hours === "number" &&
    !overCap &&
    (savedHours === null || hours < savedHours);
  const warning = removes
    ? {
        title: t("flows_retention_input_files_warning_title", {
          date: format.dateTime(hoursAgo(hours), { dateStyle: "long", timeStyle: "short" })
        }),
        body: t("flows_retention_input_files_warning")
      }
    : null;

  function submit() {
    if (save.isPending) return;
    // Nothing edited is nothing to save.
    if (draft === null) onClose();
    else if (hours === undefined) setRefused(true);
    else if (overCap) field.current?.focus();
    else if (warning && !understood) {
      setUnconfirmed(true);
      acknowledge.current?.focus();
    } else save.mutate(hours);
  }

  const cancel = (
    <Button
      label={t("cancel")}
      isDisabled={save.isPending}
      width={phone ? "100%" : undefined}
      onClick={onClose}
    />
  );

  return (
    <Layout
      header={
        <DialogHeader
          title={t("flows_retention_input_files_change")}
          subtitle={t("flows_retention_input_files_dialog_subtitle")}
          onOpenChange={(next) => {
            if (!next) onClose();
          }}
        />
      }
      content={
        <LayoutContent>
          <form
            id={formId}
            noValidate
            className="flex flex-col gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              submit();
            }}
          >
            <div className="flex flex-col gap-2">
              <TextInput
                ref={field}
                // The one value the dialog is opened for (Astryx's Dialog focuses it on open).
                data-autofocus=""
                label={t("flows_retention_input_files_hours_label")}
                description={hint}
                value={text}
                onChange={(value) => {
                  setDraft(value);
                  // A new value is a new decision: it is confirmed on its own.
                  setUnderstood(false);
                  setUnconfirmed(false);
                }}
                inputMode="numeric"
                autoComplete="off"
                // Only the box for the number is narrow; it draws the unit after itself,
                // only with a value.
                controlStyle={
                  {
                    width: "12rem",
                    "--unit": text.trim() === "" ? undefined : JSON.stringify(t("hours"))
                  } as CSSProperties
                }
                controlClassName="after:text-ax-text-secondary after:pointer-events-none after:absolute after:start-full after:ms-3 after:whitespace-nowrap after:content-[var(--unit)]"
                statusVariant="detached"
                hasClear
                // Read-only, not disabled: it keeps focus, and a refusal marks the value sent.
                isReadOnly={save.isPending}
                // The unit, as the drawn one is no text, then the warning.
                aria-describedby={warning ? `${unitId} ${warningId}` : unitId}
                status={problem ? { type: "error", message: problem } : undefined}
              />
              <span id={unitId} hidden>
                {t("hours")}
              </span>
            </div>
            {warning ? (
              <>
                <Banner
                  id={warningId}
                  status="warning"
                  title={warning.title}
                  description={warning.body}
                  collapsible={false}
                />
                <CheckboxInput
                  ref={acknowledge}
                  label={t("flows_retention_input_files_ack")}
                  aria-describedby={warningId}
                  value={understood}
                  onChange={(value) => {
                    setUnderstood(value);
                    if (value) setUnconfirmed(false);
                  }}
                  isRequired
                  isDisabled={save.isPending}
                  status={
                    unconfirmed
                      ? { type: "error", message: t("flows_retention_input_files_ack_required") }
                      : undefined
                  }
                />
              </>
            ) : null}
          </form>
        </LayoutContent>
      }
      footer={
        <LayoutFooter>
          <div className={phone ? "flex flex-col gap-2" : "flex flex-wrap justify-end gap-2"}>
            {phone ? null : cancel}
            <Button
              type="submit"
              form={formId}
              variant={warning ? "destructive" : "primary"}
              label={warning ? t("flows_retention_save_anyway") : t("save")}
              isLoading={save.isPending}
              isInterruptible
              width={phone ? "100%" : undefined}
            />
            {phone ? cancel : null}
          </div>
        </LayoutFooter>
      }
    />
  );
}
