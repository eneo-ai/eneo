import { Button, type ButtonProps } from "@astryxdesign/core/Button";
import { useAnnounce, useMediaQuery } from "@astryxdesign/core/hooks";
import { Layout, LayoutContent, type LayoutProps } from "@astryxdesign/core/Layout";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { History } from "lucide-react";
import { useTranslations } from "use-intl";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { TextInput } from "@/components/astryx/text-input";
import { toastApiError } from "@/lib/api/toast";
import { keepFocusVisible } from "../keep-focus-visible";
import { refusalText } from "./run-messages";
import {
  fitRunLabel,
  RUN_LABEL_MAX_LENGTH,
  reuseProposal,
  takesReusableInput
} from "./start-run-checks";
import { RunAnswer } from "./run-answer";
import { fieldLabel, formEntry, type FormValues } from "./run-contract";
import { getRunForReuse, lastOwnRunQueryOptions, runKeys, type RunContract } from "./runs-api";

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
      controlClassName="min-h-8"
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

/** On short screens a fixed heading and actions can squeeze out the entire form.
 * Let the dialog scroll as one unit, keeping the fields mounted on rotation. */
export function RunDialogLayout({
  content,
  label,
  focusable = false,
  focusContent = false,
  ...slots
}: Pick<LayoutProps, "content" | "header" | "footer"> & {
  label: string;
  focusable?: boolean;
  focusContent?: boolean;
}) {
  const lowViewport = useMediaQuery("(height < 30rem)");
  const [cramped, setCramped] = useState(false);
  const layout = useRef<HTMLDivElement>(null);
  const region = useRef<HTMLDivElement>(null);
  const observeContent = useCallback(
    (element: HTMLDivElement | null) => {
      region.current = element;
      // The preview focuses the entire region. Scrolling it into view on resize
      // would move the heading off screen when the whole dialog scrolls.
      if (!focusContent) return keepFocusVisible(element);
    },
    [focusContent]
  );
  useLayoutEffect(() => {
    if (!focusContent || !region.current) return;
    if (layout.current) layout.current.scrollTop = 0;
    region.current.scrollTop = 0;
    region.current.focus({ preventScroll: true });
  }, [focusContent]);
  const hasContent = content != null;
  useLayoutEffect(() => {
    const outer = layout.current;
    const body = region.current;
    if (!outer || !body || lowViewport) return;
    // Large text and wrapping titles can leave too little room even on a tall
    // screen. Subtract the same header and footer in either scrolling mode.
    const observer = new ResizeObserver(() => {
      if (!outer.clientHeight) return;
      const available = outer.clientHeight - (outer.scrollHeight - body.clientHeight);
      const line = parseFloat(getComputedStyle(body).fontSize);
      setCramped(available < 10 * line);
    });
    observer.observe(outer);
    observer.observe(body);
    return () => observer.disconnect();
  }, [hasContent, lowViewport]);
  const short = lowViewport || cramped;
  return (
    <Layout
      {...slots}
      ref={layout}
      defaultHasDividers
      height={short ? "auto" : "fill"}
      className={short ? "overflow-y-auto" : undefined}
      content={
        content != null ? (
          <LayoutContent
            ref={observeContent}
            role="region"
            label={label}
            tabIndex={focusable || focusContent ? 0 : undefined}
            isScrollable={!short}
            className="py-1.5 focus-visible:-outline-offset-2"
          >
            {content}
          </LayoutContent>
        ) : null
      }
    />
  );
}

/** A choice must remain readable at enlarged text sizes without hovering. */
export function RunFormAction({ label, ...props }: ButtonProps) {
  return (
    <Button {...props} label={label} className="h-auto min-h-8 py-1 pointer-coarse:min-h-11">
      <span className="wrap-anywhere whitespace-normal">{label}</span>
    </Button>
  );
}

type Proposal = ReturnType<typeof reuseProposal>;
export type AnswerPreview = Proposal & { version: number };

function PreviousAnswers({
  preview,
  values,
  freeText,
  differentVersion,
  hasName,
  hasFiles
}: {
  preview: AnswerPreview;
  values: FormValues;
  freeText: string;
  differentVersion: boolean;
  hasName: boolean;
  hasFiles: boolean;
}) {
  const t = useTranslations();
  return (
    <div className="text-ax-text flex flex-col gap-3 text-sm wrap-anywhere [&_p]:m-0">
      {differentVersion && <p>{t("flow_run_more_reuse_version")}</p>}
      {hasName && <p>{t("flow_run_more_reuse_name_kept")}</p>}
      {hasFiles && <p>{t("flow_run_more_reuse_files_kept")}</p>}
      {preview.skipped && <p>{t("flow_run_more_reuse_skipped")}</p>}
      <dl className="@container m-0 flex flex-col gap-4">
        {preview.changes.map(({ field, value }) => {
          const current = field ? formEntry(values, field.name) : freeText;
          const replacing =
            current && (Array.isArray(current) ? current.length > 0 : !!current.trim());
          return (
            <div
              key={field ? `field-${field.name}` : "free-text"}
              className="grid grid-cols-1 gap-1 @md:grid-cols-2 @md:gap-x-5"
            >
              <dt className="col-span-full font-semibold">
                {field ? fieldLabel(field) : t("flow_runs_free_text")}
              </dt>
              {replacing && (
                <dd className="text-ax-text-secondary m-0 whitespace-pre-wrap">
                  <span className="block text-xs">{t("flow_run_more_reuse_current")}</span>
                  <RunAnswer field={field} value={current} />
                </dd>
              )}
              <dd className="m-0 whitespace-pre-wrap only-of-type:col-span-full">
                {value.length ? (
                  <>
                    {replacing && (
                      <span className="text-ax-text-secondary block text-xs">
                        {t("flow_run_more_reuse_after")}
                      </span>
                    )}
                    <RunAnswer field={field} value={value} />
                  </>
                ) : (
                  t("flow_run_more_reuse_clear")
                )}
              </dd>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

/** The form cancels synchronously on edits, even if a field is emptied again. */
export function useLastInput({
  flowId,
  contract,
  enabled: available,
  hasRejectedEntry,
  values,
  freeText,
  speakerCountField,
  hasName,
  hasFiles,
  recording,
  preview,
  onPreview,
  onApply
}: {
  flowId: string;
  contract: RunContract;
  enabled: boolean;
  hasRejectedEntry: boolean;
  values: FormValues;
  freeText: string;
  speakerCountField: string | null | undefined;
  hasName: boolean;
  hasFiles: boolean;
  recording: () => boolean;
  preview: AnswerPreview | null;
  onPreview: (preview: AnswerPreview | null) => void;
  onApply: (changes: Proposal["changes"]) => void;
}) {
  const t = useTranslations();
  const announce = useAnnounce();
  const client = useQueryClient();
  const enabled = available && !hasRejectedEntry;
  const reusable = takesReusableInput(contract);
  const last = lastOwnRunQueryOptions(flowId);
  const source = useQuery({ ...last, enabled: reusable }).data;
  const reading = useRef<AbortController | null>(null);
  const [pending, setPending] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const [notice, setNotice] = useState<{ message: string; keepOnEdit?: boolean }>();
  const cancel = useCallback(() => {
    reading.current?.abort();
    reading.current = null;
    setPending(false);
    onPreview(null);
    setNotice(undefined);
  }, [onPreview]);
  const onEdit = useCallback(() => {
    // Keep the explanation through subsequent keystrokes, without repeating it.
    if (!reading.current && notice?.keepOnEdit) return;
    const loading = pending && reading.current;
    cancel();
    if (loading) {
      const message = t("flow_run_more_reuse_interrupted");
      setNotice({ message, keepOnEdit: true });
      announce(message);
    }
  }, [announce, cancel, notice, pending, t]);
  const outdated = useCallback(() => {
    cancel();
    const message = t("flow_run_more_reuse_updated");
    setNotice({ message });
    announce(message);
  }, [announce, cancel, t]);
  // Cancel on unmount too, but only explain a superseded request in a form
  // that is still open. Explicit cancellation already cleared the request.
  useLayoutEffect(() => {
    if (reading.current) outdated();
    else cancel();
    return () => reading.current?.abort();
  }, [cancel, outdated, flowId, contract, enabled, source?.id, source?.flow_version]);

  if (!reusable || !source || source.flow_id !== flowId)
    return { cancel, onEdit, trigger, control: null };
  const { id, flow_version: version } = source;
  const differentVersion = version !== contract.published_flow_version;

  // Query updates can land before React commits the new source or contract.
  function current() {
    const newest = client.getQueryData(last.queryKey);
    const active = client.getQueryState(runKeys.contract(flowId));
    return (
      enabled &&
      newest?.id === id &&
      newest.flow_version === version &&
      active?.status === "success" &&
      active.data === contract &&
      !recording()
    );
  }

  function report(message: string) {
    reading.current = null;
    setNotice({ message });
    announce(message);
  }

  function apply(next: Proposal) {
    if (!reading.current) return;
    if (!current()) return outdated();
    cancel();
    onApply(next.changes);
    report(t("flow_run_more_reuse_done"));
  }

  async function load() {
    cancel();
    if (recording()) return report(t("flow_run_more_reuse_recording"));
    if (!current()) return outdated();
    const request = new AbortController();
    reading.current = request;
    setPending(true);
    try {
      const run = await getRunForReuse(flowId, id, request.signal);
      if (request.signal.aborted) return;
      if (!current()) return outdated();
      if (run.id !== id || run.flow_id !== flowId || run.flow_version !== version) {
        report(t("flow_run_more_reuse_failed"));
        return;
      }
      const next = reuseProposal(
        contract,
        run.input_payload_json,
        values,
        freeText,
        speakerCountField
      );
      if (!next.changes.length) {
        report(
          [t("flow_run_more_reuse_none"), next.skipped && t("flow_run_more_reuse_skipped")]
            .filter(Boolean)
            .join(" ")
        );
      } else if (differentVersion || next.replaces || hasName || hasFiles || next.skipped) {
        onPreview({ ...next, version });
      } else {
        apply(next);
      }
    } catch (error) {
      if (!request.signal.aborted) {
        if (!current()) return outdated();
        reading.current = null;
        toastApiError(error, t, {
          title: t("flow_run_more_reuse_failed"),
          message: refusalText(error, t)
        });
      }
    } finally {
      if (!request.signal.aborted) setPending(false);
    }
  }

  const control = (
    <div className="flex flex-col items-start gap-1">
      <RunFormAction
        ref={trigger}
        label={t("flow_run_more_reuse")}
        icon={<History aria-hidden="true" />}
        size="sm"
        isDisabled={!enabled}
        isLoading={pending}
        isInterruptible
        onClick={() => void load()}
      />
      {hasRejectedEntry ? (
        <p className="text-ax-text m-0 text-sm">{t("flow_runs_reuse_invalid")}</p>
      ) : contract.steps_requiring_input?.length ? (
        <p className="text-ax-text-secondary m-0 text-xs">{t("flow_run_more_reuse_files")}</p>
      ) : null}
      {notice && <p className="text-ax-text m-0 text-sm">{notice.message}</p>}
    </div>
  );
  return {
    cancel,
    onEdit,
    control,
    trigger,
    confirm: () => {
      if (preview) apply(preview);
    },
    comparison: preview && (
      <PreviousAnswers
        preview={preview}
        values={values}
        freeText={freeText}
        differentVersion={differentVersion}
        hasName={hasName}
        hasFiles={hasFiles}
      />
    )
  };
}
