import { Button } from "@astryxdesign/core/Button";
import { useAnnounce } from "@astryxdesign/core/hooks";
import { useMutation, useQuery } from "@tanstack/react-query";
import { History } from "lucide-react";
import { useTranslations } from "use-intl";
import { useState } from "react";
import { TextInput } from "@/components/astryx/text-input";
import { toastApiError } from "@/lib/api/toast";
import { refusalText } from "./run-messages";
import {
  fitRunLabel,
  RUN_LABEL_MAX_LENGTH,
  reusedInput,
  takesReusableInput
} from "./start-run-checks";
import { getRunDetail, lastOwnRunQueryOptions, type RunContract } from "./runs-api";

/**
 * The run's own name: optional, one line, the run page's title. Text past
 * the core's limit is left out, and the field says so.
 */
export function RunLabelField({
  value,
  onChange
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  const t = useTranslations();
  const [cut, setCut] = useState(false);
  return (
    <TextInput
      label={t("flow_run_extras_run_label")}
      description={t("flow_run_extras_run_label_hint", { max: RUN_LABEL_MAX_LENGTH })}
      value={value}
      onChange={(next) => {
        const fitted = fitRunLabel(next);
        setCut(fitted.cut);
        onChange(fitted.label);
      }}
      status={
        cut
          ? {
              type: "warning",
              message: t("flow_run_extras_run_label_cut", { max: RUN_LABEL_MAX_LENGTH })
            }
          : undefined
      }
      autoComplete="off"
      isOptional
      width="100%"
    />
  );
}

/**
 * Fills the form from the caller's newest run of this flow: its field values
 * or its free text, read from that run when asked (an audited content read).
 * Offered only when the caller has run the flow and the form has fields or a
 * free text; files are picked again.
 */
export function ReuseLastInput({
  flowId,
  contract,
  onApply
}: {
  flowId: string;
  contract: Pick<RunContract, "form_fields" | "steps_requiring_input">;
  onApply: (input: ReturnType<typeof reusedInput>) => void;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const reusable = takesReusableInput(contract);
  const last = useQuery({ ...lastOwnRunQueryOptions(flowId), enabled: reusable });
  const read = useMutation({
    mutationFn: (runId: string) => getRunDetail(flowId, runId),
    onSuccess: (run) => {
      onApply(reusedInput(contract, run.input_payload_json));
      announce(t("flow_run_more_reuse_done"));
    },
    onError: (error) =>
      toastApiError(error, t, {
        title: t("flow_run_more_reuse_failed"),
        message: refusalText(error, t)
      })
  });
  const run = last.data;
  if (!reusable || !run) return null;
  return (
    <div className="flex flex-col items-start gap-1">
      <Button
        label={t("flow_run_more_reuse")}
        icon={<History aria-hidden="true" />}
        size="sm"
        isLoading={read.isPending}
        isInterruptible
        onClick={() => {
          if (!read.isPending) read.mutate(run.id);
        }}
      />
      {(contract.steps_requiring_input ?? []).length > 0 ? (
        <p className="text-ax-text-secondary m-0 text-xs">{t("flow_run_more_reuse_files")}</p>
      ) : null}
    </div>
  );
}
